"""The gRPC client of ot-engine: one channel per process, bounded calls, typed failures.

Sources read for the pinned ``grpcio`` 1.85: the Python basics guide (server streaming),
https://grpc.github.io/grpc/python/grpc.html (channel options, per-call ``timeout``,
``Call.cancel``, ``RpcError.code``), https://grpc.io/docs/guides/status-codes/ and
https://grpc.io/docs/guides/keepalive/.

* **One channel per process, created lazily.** A forked Celery child must never inherit its
  parent's channel, so the singleton is keyed by pid.
* **Every call has a deadline.** Unary calls take a short one; the job stream takes the job's
  own bound, so a dead engine can never hold a task forever.
* **The contract is checked before the first dispatch and after every reconnect.**
  ``capacity()`` caches ``AdminService.Capacity`` for a short time, drops the cache when the channel
  leaves ``READY`` and runs ``contract.check_capacity`` on every refresh.
* **The internal secret travels as call metadata**, read from its file by ``http_auth``.
  TLS (mTLS under the PKI overlay) is a deployment layer on this same channel; the internal
  compose network carries it in the clear today, like the sidecar did.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Sequence
from typing import Final

import grpc
from google.protobuf.message import Message

from app.core.env import env_str
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc
from app.engine_client.admin_status import grpc_target
from app.engine_client.contract import ContractMismatchError
from app.engine_client.contract import FeatureNotAdvertisedError
from app.engine_client.contract import check_capacity
from app.engine_client.contract import stamp_required_features
from app.engine_client.errors import EngineCancelledError
from app.engine_client.errors import EngineError
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.errors import EnginePreconditionError
from app.engine_client.errors import error_from_job_error
from app.engine_client.errors import error_from_rpc
from app.engine_client.http_auth import AUTH_FILE_ENV
from app.engine_client.http_auth import EngineSecretError
from app.engine_client.http_auth import engine_auth_headers
from app.engine_client.location import engine_base_url
from app.engine_client.mapping import ResultAssembler

logger = logging.getLogger(__name__)

#: ``server.max_message_bytes`` of the engine; both sides set it explicitly (contract rule 5).
MAX_MESSAGE_BYTES: Final = 16 * 1024 * 1024
#: How long one ``AdminService.Capacity`` answer is trusted.
CAPACITY_TTL_S: Final = 30.0
#: Deadline of a unary call (capacity, cancel). Forget walks the spool, so it gets longer.
UNARY_TIMEOUT_S: Final = 5.0
FORGET_TIMEOUT_S: Final = 20.0

#: gRPC's own retry for the calls that are a pure function of their request
#: (https://grpc.io/docs/guides/retry/, the ``retryPolicy`` of
#: https://github.com/grpc/grpc/blob/master/doc/service_config.md): every ``Text`` call, and
#: ``Media.Probe``, which reads a container header and changes nothing. A call refused at
#: admission (``RESOURCE_EXHAUSTED``, a full class queue) or by a restarting engine
#: (``UNAVAILABLE``) is safe to send again; the attempts and their backoff all fall inside the
#: call's own deadline. Jobs and Embed keep their own outcome table and are not retried here.
_RETRY_CONFIG: Final = json.dumps(
    {
        "methodConfig": [
            {
                "name": [
                    {"service": "ot_engine.v1.TextService"},
                    {"service": "ot_engine.v1.MediaService", "method": "Probe"},
                ],
                "retryPolicy": {
                    "maxAttempts": 4,
                    "initialBackoff": "0.5s",
                    "maxBackoff": "5s",
                    "backoffMultiplier": 2,
                    "retryableStatusCodes": ["RESOURCE_EXHAUSTED", "UNAVAILABLE"],
                },
            }
        ]
    }
)

_CHANNEL_OPTIONS: Final = (
    ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
    ("grpc.max_send_message_length", MAX_MESSAGE_BYTES),
    # A silent peer is found in 40 s, not at the call deadline (hours for a long file).
    ("grpc.keepalive_time_ms", 30_000),
    ("grpc.keepalive_timeout_ms", 10_000),
    ("grpc.service_config", _RETRY_CONFIG),
)


def engine_registered() -> bool:
    """Whether this deployment runs an engine (docker-compose.yml mounts the secret file)."""
    return bool(env_str(AUTH_FILE_ENV).strip())


def engine_target() -> str:
    """``host:port`` of the engine's gRPC listener (the host of ``OT_ENGINE_URL``)."""
    return grpc_target(engine_base_url())


class SubmitStream:
    """The events of one ``JobsService.Submit``, with chunked results reassembled.

    Iterating yields ``JobEvent`` messages. A chunked result is folded into one ``result``
    event. A failure ends the iteration with a typed ``EngineError``; the ``cancelled`` event is
    yielded for the caller to act on. ``cancel()`` drops the *stream* only: the engine keeps
    the job and a later ``submit`` with the same ``job_id`` reattaches to it.
    """

    def __init__(self, call: grpc.Call, assembler: ResultAssembler) -> None:
        """Wrap a started call."""
        self._call = call
        self._assembler = assembler
        self._detached = threading.Event()

    def cancel(self) -> None:
        """Detach from the job (client side only)."""
        self._detached.set()
        self._call.cancel()

    def __iter__(self) -> Iterator[pb.JobEvent]:
        """Yield events until the stream ends."""
        try:
            for response in self._call:
                folded = self._fold(response.event)
                if folded is not None:
                    yield folded
        except grpc.RpcError as exc:
            if self._detached.is_set():
                raise EngineCancelledError("stream detached by this client") from exc
            raise error_from_rpc(exc) from exc

    def _fold(self, event: pb.JobEvent) -> pb.JobEvent | None:
        kind = event.WhichOneof("kind")
        if kind == "error":
            raise error_from_job_error(event.error)
        if kind != "result_chunk":
            return event
        result = self._assembler.feed(event.result_chunk)
        return None if result is None else pb.JobEvent(result=result)


class EngineClient:
    """Calls to one engine over one channel."""

    def __init__(
        self,
        target: str,
        *,
        headers: Callable[[], dict[str, str]] = engine_auth_headers,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Open the channel lazily on first use."""
        self._target = target
        self._headers = headers
        self._clock = clock
        self._channel: grpc.Channel | None = None
        self._lock = threading.Lock()
        self._features: frozenset[str] | None = None
        self._models: frozenset[str] = frozenset()
        self._features_at = 0.0

    def _open(self) -> grpc.Channel:
        with self._lock:
            if self._channel is None:
                self._channel = grpc.insecure_channel(self._target, options=_CHANNEL_OPTIONS)
                self._channel.subscribe(self._on_connectivity)
            return self._channel

    def _stubs(self) -> tuple[engine_pb2_grpc.JobsServiceStub, engine_pb2_grpc.AdminServiceStub]:
        channel = self._open()
        return engine_pb2_grpc.JobsServiceStub(channel), engine_pb2_grpc.AdminServiceStub(channel)

    def _on_connectivity(self, state: grpc.ChannelConnectivity) -> None:
        # A channel that fell out of READY may now face a restarted engine of another build.
        if state in (grpc.ChannelConnectivity.TRANSIENT_FAILURE, grpc.ChannelConnectivity.IDLE):
            self.invalidate()

    def invalidate(self) -> None:
        """Forget the cached capacity so the next dispatch reads and checks it again."""
        self._features = None

    def _metadata(self) -> list[tuple[str, str]]:
        try:
            return [(k.lower(), v) for k, v in self._headers().items()]
        except EngineSecretError as exc:
            raise EnginePreconditionError(str(exc), status="UNAUTHENTICATED") from None

    def capacity(self) -> frozenset[str]:
        """The engine's features, from a cache of at most ``CAPACITY_TTL_S``.

        Raises:
            EnginePreconditionError: The engine speaks another contract major, or the secret
                cannot be read.
            EngineError: The call failed (typed by its status).
        """
        now = self._clock()
        if self._features is not None and now - self._features_at < CAPACITY_TTL_S:
            return self._features
        _, admin = self._stubs()
        try:
            reply = admin.Capacity(
                pb.CapacityRequest(), timeout=UNARY_TIMEOUT_S, metadata=self._metadata()
            )
        except grpc.RpcError as exc:
            self.invalidate()
            raise error_from_rpc(exc) from exc
        try:
            features = check_capacity(reply)
        except ContractMismatchError as exc:
            raise EnginePreconditionError(str(exc), status="FAILED_PRECONDITION") from exc
        self._features, self._features_at = features, now
        self._models = frozenset(reply.loaded_models)
        return features

    def capacity_reply(self) -> pb.CapacityResponse:
        """A fresh ``AdminService.Capacity`` answer, contract-checked and never cached.

        For a decision that depends on a count that changes by the second (free live slots):
        ``capacity()`` trusts its answer for ``CAPACITY_TTL_S`` and returns features only.

        Raises:
            EnginePreconditionError: The engine speaks another contract major, or the secret
                cannot be read.
            EngineError: The call failed (typed by its status).
        """
        _, admin = self._stubs()
        try:
            reply: pb.CapacityResponse = admin.Capacity(
                pb.CapacityRequest(), timeout=UNARY_TIMEOUT_S, metadata=self._metadata()
            )
        except grpc.RpcError as exc:
            raise error_from_rpc(exc) from exc
        try:
            check_capacity(reply)
        except ContractMismatchError as exc:
            raise EnginePreconditionError(str(exc), status="FAILED_PRECONDITION") from exc
        return reply

    def served_models(self) -> frozenset[str]:
        """The model ids the engine serves (``CapacityResponse.loaded_models``), cached as ``capacity``.

        Raises:
            EngineError: As ``capacity``.
        """
        self.capacity()
        return self._models

    def submit(self, request: pb.SubmitRequest, *, timeout_s: float) -> SubmitStream:
        """Start (or reattach to) a job and return its event stream.

        Args:
            request: The job, built by ``request_builder.build_job_request`` against the
                features ``capacity()`` returned (it carries its own ``required_features``).
            timeout_s: Deadline of the whole stream.

        Raises:
            EngineError: Capacity could not be read or its contract major is not ours.
        """
        self.capacity()
        jobs, _ = self._stubs()
        call = jobs.Submit(request, timeout=timeout_s, metadata=self._metadata())
        return SubmitStream(call, ResultAssembler(MAX_MESSAGE_BYTES * 4))

    def embed(self, request: pb.EmbedRequest, *, timeout_s: float) -> pb.EmbedResponse:
        """One ``EmbedService.Embed`` call, after the contract and feature check.

        Args:
            request: Built by ``engine_client.embed``; its ``required_features`` is stamped here.
            timeout_s: The call's gRPC deadline.

        Raises:
            EngineFeatureMissingError: The request needs a feature the engine does not serve;
                nothing was sent.
            EngineError: The call failed (typed by its status, with the engine's retry delay).
        """
        try:
            stamp_required_features(request, self.capacity())
        except FeatureNotAdvertisedError as exc:
            raise EngineFeatureMissingError(str(exc), status="FAILED_PRECONDITION") from exc
        stub = engine_pb2_grpc.EmbedServiceStub(self._open())
        try:
            reply: pb.EmbedResponse = stub.Embed(
                request, timeout=timeout_s, metadata=self._metadata()
            )
        except grpc.RpcError as exc:
            # A failed call may mean a restarted engine of another build: check it again.
            self.invalidate()
            raise error_from_rpc(exc) from exc
        return reply

    def align(self, request: pb.AlignRequest, *, timeout_s: float) -> pb.AlignResponse:
        """One ``MediaService.Align`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.MediaServiceStub(self._stamped(request))
        reply: pb.AlignResponse = self._unary(stub.Align, request, timeout_s)
        return reply

    def cluster(
        self, requests: Iterator[pb.ClusterRequest], *, timeout_s: float
    ) -> pb.ClusterResponse:
        """One ``Embed.Cluster`` call: stamps the first chunk's options, then streams every chunk.

        Args:
            requests: Built by ``engine_client.cluster``; the first chunk carries the options.
            timeout_s: The call's gRPC deadline.

        Raises:
            EngineFeatureMissingError: The engine does not serve ``speakers.cluster``; nothing
                was sent.
            EngineError: The call failed (typed by its status, with the engine's retry delay).
        """
        first = next(requests)
        try:
            stamp_required_features(first.options, self.capacity())
        except FeatureNotAdvertisedError as exc:
            raise EngineFeatureMissingError(str(exc), status="FAILED_PRECONDITION") from exc
        stub = engine_pb2_grpc.EmbedServiceStub(self._open())
        try:
            reply: pb.ClusterResponse = stub.Cluster(
                itertools.chain([first], requests), timeout=timeout_s, metadata=self._metadata()
            )
        except grpc.RpcError as exc:
            # A failed call may mean a restarted engine of another build: check it again.
            self.invalidate()
            raise error_from_rpc(exc) from exc
        return reply

    def classify(self, request: pb.ClassifyRequest, *, timeout_s: float) -> pb.ClassifyResponse:
        """One ``Text.Classify`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.TextServiceStub(self._stamped(request))
        reply: pb.ClassifyResponse = self._unary(stub.Classify, request, timeout_s)
        return reply

    def detect_pii(self, request: pb.DetectPiiRequest, *, timeout_s: float) -> pb.DetectPiiResponse:
        """One ``Text.DetectPii`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.TextServiceStub(self._stamped(request))
        reply: pb.DetectPiiResponse = self._unary(stub.DetectPii, request, timeout_s)
        return reply

    def rerank(self, request: pb.RerankRequest, *, timeout_s: float) -> pb.RerankResponse:
        """One ``Text.Rerank`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.TextServiceStub(self._stamped(request))
        reply: pb.RerankResponse = self._unary(stub.Rerank, request, timeout_s)
        return reply

    def sentences(self, request: pb.SentencesRequest, *, timeout_s: float) -> pb.SentencesResponse:
        """One ``Text.Sentences`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.TextServiceStub(self._stamped(request))
        reply: pb.SentencesResponse = self._unary(stub.Sentences, request, timeout_s)
        return reply

    def stem(self, request: pb.StemRequest, *, timeout_s: float) -> pb.StemResponse:
        """One ``Text.Stem`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.TextServiceStub(self._stamped(request))
        reply: pb.StemResponse = self._unary(stub.Stem, request, timeout_s)
        return reply

    def stopwords(self, request: pb.StopwordsRequest, *, timeout_s: float) -> pb.StopwordsResponse:
        """One ``Text.Stopwords`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.TextServiceStub(self._stamped(request))
        reply: pb.StopwordsResponse = self._unary(stub.Stopwords, request, timeout_s)
        return reply

    def word_tokens(
        self, request: pb.WordTokensRequest, *, timeout_s: float
    ) -> pb.WordTokensResponse:
        """One ``Text.WordTokens`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.TextServiceStub(self._stamped(request))
        reply: pb.WordTokensResponse = self._unary(stub.WordTokens, request, timeout_s)
        return reply

    def media_probe(self, request: pb.ProbeRequest, *, timeout_s: float) -> pb.ProbeResponse:
        """One ``MediaService.Probe`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.MediaServiceStub(self._stamped(request))
        reply: pb.ProbeResponse = self._unary(stub.Probe, request, timeout_s)
        return reply

    def media_thumbnail(
        self, request: pb.ThumbnailRequest, *, timeout_s: float
    ) -> pb.ThumbnailResponse:
        """One ``MediaService.Thumbnail`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.MediaServiceStub(self._stamped(request))
        reply: pb.ThumbnailResponse = self._unary(stub.Thumbnail, request, timeout_s)
        return reply

    def media_redact(
        self, request: pb.RedactRequest, *, timeout_s: float
    ) -> Iterator[pb.RedactResponse]:
        """A ``MediaService.Redact`` stream, after the contract and feature check (see ``embed``).

        The feature check happens here, before the stream is returned; a failure while the
        chunks arrive is raised from the iteration as the typed ``EngineError``.
        """
        stub = engine_pb2_grpc.MediaServiceStub(self._stamped(request))
        call = stub.Redact(request, timeout=timeout_s, metadata=self._metadata())
        return self._chunks(call)

    def media_render(
        self, request: pb.RenderRequest, *, timeout_s: float
    ) -> Iterator[pb.RenderResponse]:
        """A ``MediaService.Render`` stream, checked and consumed as ``media_redact``."""
        stub = engine_pb2_grpc.MediaServiceStub(self._stamped(request))
        call = stub.Render(request, timeout=timeout_s, metadata=self._metadata())
        return self._chunks(call)

    def media_stitch(
        self, request: pb.StitchRequest, *, timeout_s: float
    ) -> Iterator[pb.StitchResponse]:
        """A ``MediaService.Stitch`` stream, checked and consumed as ``media_redact``."""
        stub = engine_pb2_grpc.MediaServiceStub(self._stamped(request))
        call = stub.Stitch(request, timeout=timeout_s, metadata=self._metadata())
        return self._chunks(call)

    def media_waveform(
        self, request: pb.WaveformRequest, *, timeout_s: float
    ) -> pb.WaveformResponse:
        """One ``MediaService.Waveform`` call, after the contract and feature check (see ``embed``)."""
        stub = engine_pb2_grpc.MediaServiceStub(self._stamped(request))
        reply: pb.WaveformResponse = self._unary(stub.Waveform, request, timeout_s)
        return reply

    def _chunks[Chunk](self, call: Iterator[Chunk]) -> Iterator[Chunk]:
        try:
            yield from call
        except grpc.RpcError as exc:
            self.invalidate()
            raise error_from_rpc(exc) from exc

    def _stamped(
        self,
        request: (
            pb.AlignRequest
            | pb.ClassifyRequest
            | pb.DetectPiiRequest
            | pb.ProbeRequest
            | pb.RedactRequest
            | pb.RenderRequest
            | pb.RerankRequest
            | pb.SentencesRequest
            | pb.StemRequest
            | pb.StitchRequest
            | pb.StopwordsRequest
            | pb.ThumbnailRequest
            | pb.WaveformRequest
            | pb.WordTokensRequest
        ),
    ) -> grpc.Channel:
        """Stamp ``required_features`` (nothing is sent when one is missing); the channel."""
        try:
            stamp_required_features(request, self.capacity())
        except FeatureNotAdvertisedError as exc:
            raise EngineFeatureMissingError(str(exc), status="FAILED_PRECONDITION") from exc
        return self._open()

    def _unary(self, method: Callable[..., Message], request: Message, timeout_s: float) -> Message:
        try:
            return method(request, timeout=timeout_s, metadata=self._metadata())
        except grpc.RpcError as exc:
            # A failed call may mean a restarted engine of another build: check it again.
            self.invalidate()
            raise error_from_rpc(exc) from exc

    def cancel(self, job_id: str) -> bool:
        """Ask the engine to cancel a job; ``False`` when it did not know it (not an error)."""
        jobs, _ = self._stubs()
        try:
            reply = jobs.Cancel(
                pb.CancelRequest(job_id=job_id), timeout=UNARY_TIMEOUT_S, metadata=self._metadata()
            )
        except grpc.RpcError as exc:
            raise error_from_rpc(exc) from exc
        return bool(reply.found)

    def erase_file_state(self, file_ref: str) -> pb.ForgetResponse:
        """Erase everything the engine holds for one file (erasure)."""
        jobs, _ = self._stubs()
        try:
            reply: pb.ForgetResponse = jobs.Forget(
                pb.ForgetRequest(file_ref=file_ref),
                timeout=FORGET_TIMEOUT_S,
                metadata=self._metadata(),
            )
        except grpc.RpcError as exc:
            raise error_from_rpc(exc) from exc
        return reply

    def held_file_state(self, file_refs: Sequence[str]) -> pb.HoldingsResponse:
        """What the engine still holds for ``file_refs``, summed (erasure evidence; read-only)."""
        jobs, _ = self._stubs()
        try:
            reply: pb.HoldingsResponse = jobs.Holdings(
                pb.HoldingsRequest(file_refs=file_refs),
                timeout=FORGET_TIMEOUT_S,
                metadata=self._metadata(),
            )
        except grpc.RpcError as exc:
            raise error_from_rpc(exc) from exc
        return reply

    def close(self) -> None:
        """Close the channel."""
        with self._lock:
            channel, self._channel = self._channel, None
        if channel is not None:
            channel.close()


_singleton: tuple[int, str, EngineClient] | None = None
_singleton_lock = threading.Lock()


def get_client() -> EngineClient:
    """The process's client: created on first use, recreated in a forked child."""
    global _singleton
    target = engine_target()
    with _singleton_lock:
        if _singleton is None or _singleton[0] != os.getpid() or _singleton[1] != target:
            _singleton = (os.getpid(), target, EngineClient(target))
        return _singleton[2]


__all__ = [
    "EngineClient",
    "EngineError",
    "SubmitStream",
    "engine_registered",
    "engine_target",
    "get_client",
]
