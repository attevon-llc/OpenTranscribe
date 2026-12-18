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
from typing import TYPE_CHECKING
from typing import Final

import grpc
from google.protobuf.message import Message

from app.core.env import env_str
from app.core.tracing import end_engine_span
from app.core.tracing import engine_call
from app.core.tracing import engine_metadata
from app.core.tracing import start_engine_span
from app.engine_client import affinity
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc
from app.engine_client.admin_status import grpc_target
from app.engine_client.contract import ContractMismatchError
from app.engine_client.contract import EngineRequest
from app.engine_client.contract import FeatureNotAdvertisedError
from app.engine_client.contract import check_capacity
from app.engine_client.contract import required_features
from app.engine_client.contract import stamp_required_features
from app.engine_client.dispatch import Dispatcher
from app.engine_client.errors import EngineBusyError
from app.engine_client.errors import EngineCancelledError
from app.engine_client.errors import EngineError
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.errors import EnginePreconditionError
from app.engine_client.errors import EngineUnavailableError
from app.engine_client.errors import error_from_job_error
from app.engine_client.errors import error_from_rpc
from app.engine_client.fleet import RegistryUnavailableError
from app.engine_client.fleet import fleet_enabled
from app.engine_client.fleet import merge_forget
from app.engine_client.http_auth import AUTH_FILE_ENV
from app.engine_client.http_auth import EngineSecretError
from app.engine_client.http_auth import engine_auth_headers
from app.engine_client.location import engine_base_url
from app.engine_client.mapping import ResultAssembler

if TYPE_CHECKING:
    from opentelemetry.trace import Span

logger = logging.getLogger(__name__)

#: ``server.max_message_bytes`` of the engine; both sides set it explicitly (contract rule 5).
MAX_MESSAGE_BYTES: Final = 16 * 1024 * 1024
#: Advertised by an engine that lists and installs its model sets (``AdminService.ListModelSets``).
MODELS_FEATURE: Final = "admin.models"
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

    def __init__(
        self,
        call: grpc.Call,
        assembler: ResultAssembler,
        errors: Callable[[grpc.RpcError], EngineError] = error_from_rpc,
        span: Span | None = None,
    ) -> None:
        """Wrap a started call; ``errors`` types a failed status; ``span`` ends with the stream."""
        self._span = span
        self._call = call
        self._assembler = assembler
        self._errors = errors
        self._detached = threading.Event()

    def cancel(self) -> None:
        """Detach from the job (client side only)."""
        self._detached.set()
        self._call.cancel()
        end_engine_span(self._span)
        self._span = None

    def __iter__(self) -> Iterator[pb.JobEvent]:
        """Yield events until the stream ends."""
        try:
            for response in self._call:
                folded = self._fold(response.event)
                if folded is not None:
                    yield folded
        except grpc.RpcError as exc:
            end_engine_span(self._span, exc)
            self._span = None
            if self._detached.is_set():
                raise EngineCancelledError("stream detached by this client") from exc
            raise self._errors(exc) from exc
        end_engine_span(self._span)
        self._span = None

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
        on_refused: Callable[[str, float | None], None] | None = None,
    ) -> None:
        """Open the channel lazily on first use.

        Args:
            target: ``host:port`` of the engine's gRPC listener.
            headers: The internal-secret metadata source.
            clock: Monotonic seconds, for the capacity cache.
            on_refused: Told ``(target, retry_after_s)`` when the engine refuses a call with
                ``RESOURCE_EXHAUSTED`` or ``UNAVAILABLE`` (the fleet dispatcher passes it over).
        """
        self._target = target
        self._headers = headers
        self._clock = clock
        self._on_refused = on_refused
        self._channel: grpc.Channel | None = None
        self._lock = threading.Lock()
        self._features: frozenset[str] | None = None
        self._models: frozenset[str] = frozenset()
        self._features_at = 0.0

    @property
    def target(self) -> str:
        """``host:port`` of this engine."""
        return self._target

    def _error(self, exc: grpc.RpcError) -> EngineError:
        """The typed error of a failed call; a refusal is reported to ``on_refused``."""
        error = error_from_rpc(exc)
        if self._on_refused is not None and isinstance(
            error, (EngineBusyError, EngineUnavailableError)
        ):
            self._on_refused(self._target, error.retry_after_s)
        return error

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

    def _metadata(self, span: Span | None = None) -> list[tuple[str, str]]:
        """The secret headers plus the W3C trace context of ``span`` (or of the current span)."""
        try:
            secret = [(k.lower(), v) for k, v in self._headers().items()]
        except EngineSecretError as exc:
            raise EnginePreconditionError(str(exc), status="UNAUTHENTICATED") from None
        return secret + engine_metadata(span)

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
            with engine_call("Capacity", self._target) as span:
                reply = admin.Capacity(
                    pb.CapacityRequest(), timeout=UNARY_TIMEOUT_S, metadata=self._metadata(span)
                )
        except grpc.RpcError as exc:
            self.invalidate()
            raise self._error(exc) from exc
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
            with engine_call("Capacity", self._target) as span:
                reply: pb.CapacityResponse = admin.Capacity(
                    pb.CapacityRequest(), timeout=UNARY_TIMEOUT_S, metadata=self._metadata(span)
                )
        except grpc.RpcError as exc:
            raise self._error(exc) from exc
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

        In a fleet, a job already submitted (a reattach) goes back to the engine that holds it,
        and a new job is remembered against this engine (``affinity``).

        Raises:
            EngineError: Capacity could not be read or its contract major is not ours.
        """
        holder = _holder_of(request.job_id, self._target)
        if holder is not None:
            return holder.submit(request, timeout_s=timeout_s)
        self.capacity()
        jobs, _ = self._stubs()
        span = start_engine_span("Submit", self._target)
        try:
            call = jobs.Submit(request, timeout=timeout_s, metadata=self._metadata(span))
        except BaseException as exc:
            end_engine_span(span, exc)
            raise
        if fleet_enabled():
            affinity.remember(request.job_id, self._target)
        return SubmitStream(
            call, ResultAssembler(MAX_MESSAGE_BYTES * 4), errors=self._error, span=span
        )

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
        served = self._serving(request)
        stub = engine_pb2_grpc.EmbedServiceStub(served._open())
        reply: pb.EmbedResponse = served._unary(stub.Embed, request, timeout_s)
        return reply

    def align(self, request: pb.AlignRequest, *, timeout_s: float) -> pb.AlignResponse:
        """One ``MediaService.Align`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.MediaServiceStub(served._open())
        reply: pb.AlignResponse = served._unary(stub.Align, request, timeout_s)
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
        served = self._serving(first.options)
        stub = engine_pb2_grpc.EmbedServiceStub(served._open())
        reply: pb.ClusterResponse = served._unary(
            stub.Cluster, itertools.chain([first], requests), timeout_s
        )
        return reply

    def classify(self, request: pb.ClassifyRequest, *, timeout_s: float) -> pb.ClassifyResponse:
        """One ``Text.Classify`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.TextServiceStub(served._open())
        reply: pb.ClassifyResponse = served._unary(stub.Classify, request, timeout_s)
        return reply

    def detect_pii(self, request: pb.DetectPiiRequest, *, timeout_s: float) -> pb.DetectPiiResponse:
        """One ``Text.DetectPii`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.TextServiceStub(served._open())
        reply: pb.DetectPiiResponse = served._unary(stub.DetectPii, request, timeout_s)
        return reply

    def rerank(self, request: pb.RerankRequest, *, timeout_s: float) -> pb.RerankResponse:
        """One ``Text.Rerank`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.TextServiceStub(served._open())
        reply: pb.RerankResponse = served._unary(stub.Rerank, request, timeout_s)
        return reply

    def sentences(self, request: pb.SentencesRequest, *, timeout_s: float) -> pb.SentencesResponse:
        """One ``Text.Sentences`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.TextServiceStub(served._open())
        reply: pb.SentencesResponse = served._unary(stub.Sentences, request, timeout_s)
        return reply

    def stem(self, request: pb.StemRequest, *, timeout_s: float) -> pb.StemResponse:
        """One ``Text.Stem`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.TextServiceStub(served._open())
        reply: pb.StemResponse = served._unary(stub.Stem, request, timeout_s)
        return reply

    def stopwords(self, request: pb.StopwordsRequest, *, timeout_s: float) -> pb.StopwordsResponse:
        """One ``Text.Stopwords`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.TextServiceStub(served._open())
        reply: pb.StopwordsResponse = served._unary(stub.Stopwords, request, timeout_s)
        return reply

    def word_tokens(
        self, request: pb.WordTokensRequest, *, timeout_s: float
    ) -> pb.WordTokensResponse:
        """One ``Text.WordTokens`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.TextServiceStub(served._open())
        reply: pb.WordTokensResponse = served._unary(stub.WordTokens, request, timeout_s)
        return reply

    def media_probe(self, request: pb.ProbeRequest, *, timeout_s: float) -> pb.ProbeResponse:
        """One ``MediaService.Probe`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.MediaServiceStub(served._open())
        reply: pb.ProbeResponse = served._unary(stub.Probe, request, timeout_s)
        return reply

    def media_thumbnail(
        self, request: pb.ThumbnailRequest, *, timeout_s: float
    ) -> pb.ThumbnailResponse:
        """One ``MediaService.Thumbnail`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.MediaServiceStub(served._open())
        reply: pb.ThumbnailResponse = served._unary(stub.Thumbnail, request, timeout_s)
        return reply

    def media_redact(
        self, request: pb.RedactRequest, *, timeout_s: float
    ) -> Iterator[pb.RedactResponse]:
        """A ``MediaService.Redact`` stream, after the contract and feature check (see ``embed``).

        The feature check happens here, before the stream is returned; a failure while the
        chunks arrive is raised from the iteration as the typed ``EngineError``.
        """
        served = self._serving(request)
        stub = engine_pb2_grpc.MediaServiceStub(served._open())
        span = start_engine_span("Redact", served._target)
        call = stub.Redact(request, timeout=timeout_s, metadata=self._metadata(span))
        return served._chunks(call, span)

    def media_render(
        self, request: pb.RenderRequest, *, timeout_s: float
    ) -> Iterator[pb.RenderResponse]:
        """A ``MediaService.Render`` stream, checked and consumed as ``media_redact``."""
        served = self._serving(request)
        stub = engine_pb2_grpc.MediaServiceStub(served._open())
        span = start_engine_span("Render", served._target)
        call = stub.Render(request, timeout=timeout_s, metadata=self._metadata(span))
        return served._chunks(call, span)

    def media_stitch(
        self, request: pb.StitchRequest, *, timeout_s: float
    ) -> Iterator[pb.StitchResponse]:
        """A ``MediaService.Stitch`` stream, checked and consumed as ``media_redact``."""
        served = self._serving(request)
        stub = engine_pb2_grpc.MediaServiceStub(served._open())
        span = start_engine_span("Stitch", served._target)
        call = stub.Stitch(request, timeout=timeout_s, metadata=self._metadata(span))
        return served._chunks(call, span)

    def media_waveform(
        self, request: pb.WaveformRequest, *, timeout_s: float
    ) -> pb.WaveformResponse:
        """One ``MediaService.Waveform`` call, after the contract and feature check (see ``embed``)."""
        served = self._serving(request)
        stub = engine_pb2_grpc.MediaServiceStub(served._open())
        reply: pb.WaveformResponse = served._unary(stub.Waveform, request, timeout_s)
        return reply

    def _chunks[Chunk](self, call: Iterator[Chunk], span: Span | None) -> Iterator[Chunk]:
        try:
            yield from call
        except grpc.RpcError as exc:
            end_engine_span(span, exc)
            self.invalidate()
            raise self._error(exc) from exc
        end_engine_span(span)

    def _serving(
        self,
        request: (
            pb.AlignRequest
            | pb.ClusterOptions
            | pb.EmbedRequest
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
    ) -> EngineClient:
        """The engine that serves ``request``, with ``required_features`` stamped for it.

        This engine when it serves every feature the request needs; in a fleet, otherwise, the
        best engine that does (capability routing). Nothing is sent when no engine serves them.

        Raises:
            EngineFeatureMissingError: No engine serves the request's features.
        """
        try:
            stamp_required_features(request, self.capacity())
            return self
        except FeatureNotAdvertisedError as exc:
            peer = _capable_peer(request, self._target)
            if peer is None:
                raise EngineFeatureMissingError(str(exc), status="FAILED_PRECONDITION") from exc
        try:
            stamp_required_features(request, peer.capacity())
        except FeatureNotAdvertisedError as exc:
            raise EngineFeatureMissingError(str(exc), status="FAILED_PRECONDITION") from exc
        return peer

    def _unary(self, method: Callable[..., Message], request: object, timeout_s: float) -> Message:
        rpc = type(request).__name__.removesuffix("Request")
        try:
            with engine_call(rpc, self._target) as span:
                return method(request, timeout=timeout_s, metadata=self._metadata(span))
        except grpc.RpcError as exc:
            # A failed call may mean a restarted engine of another build: check it again.
            self.invalidate()
            raise self._error(exc) from exc

    def cancel(self, job_id: str) -> bool:
        """Ask the engine to cancel a job; ``False`` when it did not know it (not an error).

        In a fleet the call goes to the engine the job was submitted to.
        """
        holder = _holder_of(job_id, self._target)
        if holder is not None:
            return holder.cancel(job_id)
        jobs, _ = self._stubs()
        try:
            with engine_call("Cancel", self._target) as span:
                reply = jobs.Cancel(
                    pb.CancelRequest(job_id=job_id),
                    timeout=UNARY_TIMEOUT_S,
                    metadata=self._metadata(span),
                )
        except grpc.RpcError as exc:
            raise self._error(exc) from exc
        return bool(reply.found)

    def _model_admin(self) -> engine_pb2_grpc.AdminServiceStub:
        """The admin stub, once the engine advertises ``admin.models``."""
        if MODELS_FEATURE not in self.capacity():
            raise EngineFeatureMissingError(
                f"the engine does not serve {MODELS_FEATURE}", status="FAILED_PRECONDITION"
            )
        return self._stubs()[1]

    def list_model_sets(self) -> pb.ListModelSetsResponse:
        """Every model set of the engine's manifest and what the engine holds of it.

        Raises:
            EngineError: The engine cannot be asked, or does not serve ``admin.models``.
        """
        stub = self._model_admin()
        reply: pb.ListModelSetsResponse = self._unary(
            stub.ListModelSets, pb.ListModelSetsRequest(), UNARY_TIMEOUT_S
        )
        return reply

    def install_model_set(self, name: str) -> pb.InstallModelSetResponse:
        """Start installing one model set; the engine answers at once and works in the background.

        Raises:
            EnginePreconditionError: Refused (``reason`` ``LICENCE_NOT_ACCEPTED``,
                ``MODEL_NOT_OFFERED`` or ``INSTALL_IN_PROGRESS``).
            EngineError: Any other failure of the call.
        """
        stub = self._model_admin()
        reply: pb.InstallModelSetResponse = self._unary(
            stub.InstallModelSet, pb.InstallModelSetRequest(set=name), UNARY_TIMEOUT_S
        )
        return reply

    def cancel_model_install(self, name: str) -> bool:
        """Stop the install of one set; ``False`` when it was not installing."""
        stub = self._model_admin()
        reply: pb.CancelModelInstallResponse = self._unary(
            stub.CancelModelInstall, pb.CancelModelInstallRequest(set=name), UNARY_TIMEOUT_S
        )
        return bool(reply.found)

    def uninstall_model_set(self, name: str) -> bool:
        """Remove one optional model set from the engine's models directory.

        The engine stops serving the set's model first. ``False`` when nothing of the set was on
        disk.

        Raises:
            EnginePreconditionError: Refused (``reason`` ``MODEL_IN_USE``, ``MODEL_REQUIRED``,
                ``INSTALL_IN_PROGRESS`` or ``MODEL_STORE_NOT_WRITABLE``).
            EngineError: Any other failure of the call.
        """
        stub = self._model_admin()
        reply: pb.UninstallModelSetResponse = self._unary(
            stub.UninstallModelSet, pb.UninstallModelSetRequest(set=name), UNARY_TIMEOUT_S
        )
        return bool(reply.removed)

    def set_model_precision(
        self, name: str, precision: pb.ModelPrecision
    ) -> pb.SetModelPrecisionResponse:
        """Serve one installed model set at ``precision``.

        The engine answers at once; an INT8 choice exports in the background (an EXPORTING job).

        Raises:
            EnginePreconditionError: Refused (``reason`` ``MODEL_NOT_INSTALLED``,
                ``PRECISION_UNSUPPORTED``, ``MODEL_NOT_OFFERED`` or ``INSTALL_IN_PROGRESS``).
            EngineError: Any other failure of the call.
        """
        stub = self._model_admin()
        request = pb.SetModelPrecisionRequest(set=name, precision=precision)
        reply: pb.SetModelPrecisionResponse = self._unary(
            stub.SetModelPrecision, request, UNARY_TIMEOUT_S
        )
        return reply

    def erase_file_state(self, file_ref: str) -> pb.ForgetResponse:
        """Erase everything the engines hold for one file (erasure).

        In a fleet every registered engine is asked, draining ones included (they may hold the
        file's results), and the counts are summed. An engine that cannot be asked fails the
        erasure, as one unreachable engine does without a fleet.

        Raises:
            EngineUnavailableError: In a fleet, the registry cannot be read, so the engines that
                may hold the file are unknown.
            EngineError: An engine's ``Forget`` failed.
        """
        if not fleet_enabled():
            return self._forget(file_ref)
        try:
            targets = set(_dispatcher.all_targets())
        except RegistryUnavailableError as exc:
            raise EngineUnavailableError(
                f"the engine registry cannot be read, so the engines holding {file_ref} are "
                "unknown",
                status="UNAVAILABLE",
            ) from exc
        replies = [_client_for(t)._forget(file_ref) for t in sorted(targets | {self._target})]
        return merge_forget(replies)

    def _forget(self, file_ref: str) -> pb.ForgetResponse:
        """``Forget`` on this engine only."""
        jobs, _ = self._stubs()
        try:
            with engine_call("Forget", self._target) as span:
                reply: pb.ForgetResponse = jobs.Forget(
                    pb.ForgetRequest(file_ref=file_ref),
                    timeout=FORGET_TIMEOUT_S,
                    metadata=self._metadata(span),
                )
        except grpc.RpcError as exc:
            raise self._error(exc) from exc
        return reply

    def held_file_state(self, file_refs: Sequence[str]) -> pb.HoldingsResponse:
        """What the engine still holds for ``file_refs``, summed (erasure evidence; read-only)."""
        jobs, _ = self._stubs()
        try:
            with engine_call("Holdings", self._target) as span:
                reply: pb.HoldingsResponse = jobs.Holdings(
                    pb.HoldingsRequest(file_refs=file_refs),
                    timeout=FORGET_TIMEOUT_S,
                    metadata=self._metadata(span),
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


def _observe_dispatch(seconds: float) -> None:
    from app.core.metrics import observe_dispatch_latency

    observe_dispatch_latency(seconds)


_dispatcher = Dispatcher(observe=_observe_dispatch)
_clients: tuple[int, dict[str, EngineClient]] | None = None
_clients_lock = threading.Lock()


def _client_for(target: str) -> EngineClient:
    """The process's client of ``target``: one channel per engine, new in a forked child."""
    global _clients
    with _clients_lock:
        if _clients is None or _clients[0] != os.getpid():
            _clients = (os.getpid(), {})
        clients = _clients[1]
        if target not in clients:
            clients[target] = EngineClient(target, on_refused=_dispatcher.penalize)
        return clients[target]


def _capable_peer(request: EngineRequest, current: str) -> EngineClient | None:
    """In a fleet, the best other engine serving every feature ``request`` needs."""
    if not fleet_enabled():
        return None
    target = _dispatcher.pick_target(features=required_features(request))
    return None if target is None or target == current else _client_for(target)


def _holder_of(job_id: str, current: str) -> EngineClient | None:
    """In a fleet, the client of the engine holding ``job_id`` when that is another engine."""
    if not fleet_enabled():
        return None
    target = affinity.holder(job_id)
    if target is None or target == current:
        return None
    try:
        if target not in _dispatcher.all_targets():
            return None  # the engine is gone, and the job with it: run it where the call is
    except RegistryUnavailableError:
        pass  # unknown either way: the recorded engine is the best guess
    return _client_for(target)


def models_client() -> EngineClient:
    """The client of the engine whose models directory an install writes: ``OT_ENGINE_URL``."""
    return _client_for(engine_target())


def get_client() -> EngineClient:
    """The client of the engine the next call goes to.

    Without a fleet, the one engine at ``OT_ENGINE_URL``. In a fleet (``OT_ENGINE_FLEET``),
    the best candidate in the registry (``dispatch``), falling back to ``OT_ENGINE_URL`` when
    there is none. Created on first use, recreated in a forked child.
    """
    target = _dispatcher.pick_target() if fleet_enabled() else None
    return _client_for(target or engine_target())


__all__ = [
    "EngineClient",
    "EngineError",
    "SubmitStream",
    "engine_registered",
    "engine_target",
    "get_client",
    "models_client",
]
