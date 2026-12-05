"""``Embed.Embed``: speaker vectors for windows of one stored recording (plan Wave E §1.3).

The one Python entry point to the engine's batched ``Embed`` call. The voiceprint upgrade, the
review queue's re-embed and LE-D's extractor all call :func:`embed_items`; nothing else builds an
``EmbedRequest``.

* One :class:`EmbedItem` per speaker, with the windows ALREADY selected by the §1.4 rule
  (``services/audio_segment_utils``). The engine fits each window to its model and pools them, so
  no Python code pads, tiles or averages.
* The reply's provenance is the fingerprint (:class:`EmbedFingerprint`): ``diarization_model``
  is the engine's ``repository@revision`` of the community-1 export, which embeds too.
* A failed call raises :class:`EmbedCallError` with the gRPC status name and, when the engine
  attached ``google.rpc.RetryInfo`` (https://grpc.io/docs/guides/error/), the delay it asked for.
  The caller maps statuses to outcomes (§1.3's table); this module only reports them.
* The deadline is the gRPC call deadline (``timeout=``), which is how gRPC propagates one
  (https://grpc.io/docs/guides/deadlines/): ``EmbedRequest`` has no ``deadline_s`` field.
* ``job_id`` is logged with the call. ``EmbedRequest`` has no idempotency key (unlike
  ``JobRequest``), so a retried call recomputes; the upgrade stays idempotent because every
  vector is written under its speaker's uuid.

The transport is a seam: :func:`grpc_transport` is the default until L2-F's ``EngineClient``
(one channel, cached ``Admin.Capacity``, typed errors) is merged, after which it becomes a call to
that client and nothing above this module changes.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import Literal

import grpc
from google.rpc import error_details_pb2
from grpc_status import rpc_status

from app.core.env import env_str
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client._gen import engine_pb2_grpc
from app.engine_client.admin_status import grpc_target
from app.engine_client.contract import ContractMismatchError
from app.engine_client.contract import FeatureNotAdvertisedError
from app.engine_client.contract import check_capacity
from app.engine_client.contract import stamp_required_features
from app.engine_client.http_auth import EngineSecretError
from app.engine_client.http_auth import engine_auth_headers

logger = logging.getLogger(__name__)

#: How long a capacity answer is trusted before the next call checks the contract again.
CAPACITY_TTL_S = 30.0
#: How far a returned vector's length may be from 1 (float32 rounding is far below this).
UNIT_NORM_TOLERANCE = 1e-3
CAPACITY_TIMEOUT_S = 5.0


class Priority(IntEnum):
    """The admission class of an ``Embed`` call (``engine.proto`` ``Priority``)."""

    INTERACTIVE = pb.PRIORITY_INTERACTIVE
    BACKFILL = pb.PRIORITY_BACKFILL


@dataclass(frozen=True)
class EmbedItem:
    """One speaker of one file: an opaque ``ref`` and its selected windows, in seconds."""

    ref: str
    windows: tuple[tuple[float, float], ...]


EmbedStatus = Literal["ok", "insufficient_speech", "decode_error"]


@dataclass(frozen=True)
class EmbedResult:
    """One item's answer. ``quality`` is RAW cosine (mean pairwise of the windows used)."""

    ref: str
    status: EmbedStatus
    #: Unit length (checked here; an item whose vector is not is a ``decode_error``).
    vector: tuple[float, ...] | None
    quality: float | None
    windows_used: int


@dataclass(frozen=True)
class EmbedFingerprint:
    """What computed the vectors: compared against ``speakers_v5`` ``_meta`` before any write."""

    embedding_model: str
    model_revision: str
    math: str
    engine_version: str

    def to_json(self) -> dict[str, str]:
        return {
            "embedding_model": self.embedding_model,
            "model_revision": self.model_revision,
            "math": self.math,
            "engine_version": self.engine_version,
        }


class EmbedCallError(RuntimeError):
    """The engine refused or failed the call.

    Attributes:
        status: The gRPC status name (``RESOURCE_EXHAUSTED``, ``UNAVAILABLE``, ...).
        retry_after_s: The delay the engine asked for (``RetryInfo``), when it named one.
    """

    def __init__(self, status: str, message: str = "", retry_after_s: float | None = None):
        super().__init__(f"Embed failed: {status}" + (f" ({message})" if message else ""))
        self.status = status
        self.retry_after_s = retry_after_s


#: ``(request, deadline_s) -> reply``; raises :class:`EmbedCallError`.
EmbedTransport = Callable[[pb.EmbedRequest, float], pb.EmbedReply]


def embed_items(
    *,
    bucket: str,
    key: str,
    audio_stream_index: int | None,
    items: Sequence[EmbedItem],
    priority: Priority,
    job_id: str,
    deadline_s: float,
    transport: EmbedTransport | None = None,
) -> tuple[list[EmbedResult], EmbedFingerprint]:
    """Embed every item of one stored recording in ONE call.

    Args:
        bucket: Object-store bucket of the media.
        key: Object key (the file's ``storage_path``).
        audio_stream_index: The stream to decode (#1263); ``None`` for the default.
        items: One per speaker, windows already selected.
        priority: ``BACKFILL`` for the upgrade, ``INTERACTIVE`` when a person waits.
        job_id: Logged with the call (the engine has no idempotency key for ``Embed``).
        deadline_s: The gRPC deadline of the call.
        transport: Test seam; the default is :func:`grpc_transport`.

    Returns:
        The results in request order, and the engine's fingerprint.

    Raises:
        EmbedCallError: The call failed (status name, and a retry delay when given).
    """
    request = pb.EmbedRequest(
        source=pb.Source(s3=pb.S3Object(bucket=bucket, key=key)),
        items=[
            pb.EmbedItem(
                item_id=item.ref,
                windows=[pb.TimeSpan(start_s=s, end_s=e) for s, e in item.windows],
            )
            for item in items
        ],
        priority=pb.Priority.Name(int(priority)),
    )
    if audio_stream_index is not None:
        request.audio_stream_index = audio_stream_index
    logger.info("Embed %s: %d items, deadline %.0fs", job_id, len(items), deadline_s)
    reply = (transport or grpc_transport)(request, deadline_s)
    return _results(reply, [item.ref for item in items]), _fingerprint(reply.provenance)


def _results(reply: pb.EmbedReply, refs: list[str]) -> list[EmbedResult]:
    by_ref = {vector.item_id: vector for vector in reply.vectors}
    out: list[EmbedResult] = []
    for ref in refs:
        vector = by_ref.get(ref)
        if vector is None:
            out.append(EmbedResult(ref, "decode_error", None, None, 0))
        elif vector.skipped != pb.SKIP_REASON_UNSPECIFIED or not vector.vector:
            out.append(EmbedResult(ref, "insufficient_speech", None, None, vector.windows_used))
        elif not _unit_norm(vector.vector):
            # The contract promises L2-normalised vectors and every cosine downstream assumes
            # it (numpy.dot read as raw cosine). Anything else is a fault, never written.
            logger.error("Embed: item %s came back with a non-unit vector", ref)
            out.append(EmbedResult(ref, "decode_error", None, None, int(vector.windows_used)))
        else:
            quality = float(vector.quality) if vector.HasField("quality") else None
            out.append(
                EmbedResult(ref, "ok", tuple(vector.vector), quality, int(vector.windows_used))
            )
    return out


def _unit_norm(values: Sequence[float]) -> bool:
    """Finite and of length 1 within ``UNIT_NORM_TOLERANCE``."""
    norm = math.sqrt(math.fsum(v * v for v in values))
    return math.isfinite(norm) and abs(norm - 1.0) <= UNIT_NORM_TOLERANCE


def _fingerprint(provenance: pb.Provenance) -> EmbedFingerprint:
    return EmbedFingerprint(
        embedding_model=provenance.diarization_provider,
        model_revision=provenance.diarization_model,
        math=provenance.embedding_math,
        engine_version=provenance.engine_version,
    )


# ---------------------------------------------------------------------------------------------
# The default transport (replaced by L2-F's EngineClient once it is merged)
# ---------------------------------------------------------------------------------------------

_features: tuple[float, frozenset[str]] | None = None


def _target() -> str:
    return grpc_target(env_str("DIAR_NATIVE_URL", "http://ot-engine:8710"))


def _metadata() -> list[tuple[str, str]]:
    try:
        return [(k.lower(), v) for k, v in engine_auth_headers().items()]
    except EngineSecretError as exc:
        raise EmbedCallError("UNAUTHENTICATED", str(exc)) from None


def _engine_features(channel: grpc.Channel, metadata: list[tuple[str, str]]) -> frozenset[str]:
    """The engine's features, checked against our contract major (cached for a short while)."""
    global _features
    now = time.monotonic()
    if _features is not None and now - _features[0] < CAPACITY_TTL_S:
        return _features[1]
    try:
        reply = engine_pb2_grpc.AdminStub(channel).Capacity(
            pb.CapacityRequest(), timeout=CAPACITY_TIMEOUT_S, metadata=metadata
        )
        features = check_capacity(reply)
    except grpc.RpcError as exc:
        raise _call_error(exc) from exc
    except ContractMismatchError as exc:
        raise EmbedCallError("FAILED_PRECONDITION", str(exc)) from exc
    _features = (now, features)
    return features


def grpc_transport(request: pb.EmbedRequest, deadline_s: float) -> pb.EmbedReply:
    """Send one ``EmbedRequest`` over a short-lived channel, after the contract check."""
    global _features
    metadata = _metadata()
    with grpc.insecure_channel(_target()) as channel:
        try:
            stamp_required_features(request, _engine_features(channel, metadata))
        except FeatureNotAdvertisedError as exc:
            raise EmbedCallError("FAILED_PRECONDITION", str(exc)) from exc
        try:
            reply: pb.EmbedReply = engine_pb2_grpc.EmbedStub(channel).Embed(
                request, timeout=deadline_s, metadata=metadata
            )
        except grpc.RpcError as exc:
            _features = None
            raise _call_error(exc) from exc
    return reply


def _call_error(exc: grpc.RpcError) -> EmbedCallError:
    """The status name and the ``RetryInfo`` delay of a failed call."""
    if not isinstance(exc, grpc.Call):
        return EmbedCallError("UNKNOWN")
    retry_after_s: float | None = None
    try:
        status = rpc_status.from_call(exc)
    except ValueError:
        status = None
    if status is not None:
        retry = error_details_pb2.RetryInfo()
        for detail in status.details:
            if detail.Unpack(retry):
                retry_after_s = retry.retry_delay.seconds + retry.retry_delay.nanos / 1e9
    return EmbedCallError(exc.code().name, exc.details() or "", retry_after_s)
