"""``EmbedService.Embed``: speaker vectors for windows of one stored recording (plan Wave E §1.3).

The one Python entry point to the engine's batched ``Embed`` call. The voiceprint upgrade, the
review queue's re-embed and the engine voiceprint extractor all call :func:`embed_items`;
nothing else builds an ``EmbedRequest``.

* One :class:`EmbedItem` per speaker, with the windows ALREADY selected by the §1.4 rule
  (``services/audio_segment_utils``). The engine fits each window to its model and pools them, so
  no Python code pads, tiles or averages.
* The reply's provenance is the fingerprint (:class:`EmbedFingerprint`): ``diarization_model``
  is the engine's ``repository@revision`` of the community-1 export, which embeds too.
* The call goes over the process's one ``EngineClient`` (``client.get_client``): one channel,
  the cached and checked ``AdminService.Capacity``, and the feature stamp. A failure raises the typed
  ``errors.EngineError`` that ``errors.error_from_rpc`` builds, carrying the gRPC status name
  and, when the engine attached ``google.rpc.RetryInfo``
  (https://grpc.io/docs/guides/error/), the delay it asked for. The caller maps statuses to
  outcomes (§1.3's table); this module only reports them.
* The deadline is the gRPC call deadline (``timeout=``), which is how gRPC propagates one
  (https://grpc.io/docs/guides/deadlines/): ``EmbedRequest`` has no ``deadline_s`` field.
* ``job_id`` is logged with the call. ``EmbedRequest`` has no idempotency key (unlike
  ``SubmitRequest``), so a retried call recomputes; the upgrade stays idempotent because every
  vector is written under its speaker's uuid.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import Literal

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.client import get_client
from app.engine_client.media import object_source

logger = logging.getLogger(__name__)

#: How far a returned vector's length may be from 1 (float32 rounding is far below this).
UNIT_NORM_TOLERANCE = 1e-3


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
class EmbedGender:
    """The engine's gender verdict for one item.

    ``confidence`` is the winning label's summed probability over the ``windows`` that voted
    (``ot-engine-diar`` ``gender::vote``).
    """

    label: str
    confidence: float
    windows: int


@dataclass(frozen=True)
class EmbedResult:
    """One item's answer. ``quality`` is RAW cosine (mean pairwise of the windows used)."""

    ref: str
    status: EmbedStatus
    #: Unit length (checked here; an item whose vector is not is a ``decode_error``).
    vector: tuple[float, ...] | None
    quality: float | None
    windows_used: int
    #: Set only when ``embed_items(request_gender=True)`` and the engine classified the item.
    gender: EmbedGender | None = None


@dataclass(frozen=True)
class EmbedFingerprint:
    """What computed the vectors: compared against ``speakers_v5`` ``_meta`` before any write."""

    embedding_model: str
    model_revision: str
    math: str
    engine_version: str

    def to_json(self) -> dict[str, str]:
        """The JSON-serialisable form of this value."""
        return {
            "embedding_model": self.embedding_model,
            "model_revision": self.model_revision,
            "math": self.math,
            "engine_version": self.engine_version,
        }


def embed_items(
    *,
    bucket: str,
    key: str,
    audio_stream_index: int | None,
    items: Sequence[EmbedItem],
    priority: Priority,
    job_id: str,
    deadline_s: float,
    request_gender: bool = False,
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
        request_gender: Also classify each item's gender from its windows (biometric data: the
            caller checks the privacy gates first). Needs the engine's ``embed.gender`` feature;
            an engine without it refuses the call (``EngineFeatureMissingError``).

    Returns:
        The results in request order, and the engine's fingerprint.

    Raises:
        EngineError: The call failed (``status`` name, and ``retry_after_s`` when given).
    """
    request = pb.EmbedRequest(
        source=object_source(key, bucket=bucket),
        items=[
            pb.EmbedItem(
                item_id=item.ref,
                windows=[pb.TimeSpan(start_s=s, end_s=e) for s, e in item.windows],
            )
            for item in items
        ],
        priority=pb.Priority.Name(int(priority)),
        request_gender=request_gender,
    )
    if audio_stream_index is not None:
        request.audio_stream_index = audio_stream_index
    logger.info("Embed %s: %d items, deadline %.0fs", job_id, len(items), deadline_s)
    reply = get_client().embed(request, timeout_s=deadline_s)
    return _results(reply, [item.ref for item in items]), _fingerprint(reply.provenance)


def _results(reply: pb.EmbedResponse, refs: list[str]) -> list[EmbedResult]:
    by_ref = {vector.item_id: vector for vector in reply.vectors}
    out: list[EmbedResult] = []
    for ref in refs:
        vector = by_ref.get(ref)
        if vector is None:
            out.append(EmbedResult(ref, "decode_error", None, None, 0))
        elif vector.skipped != pb.SKIP_REASON_UNSPECIFIED or not vector.vector:
            out.append(
                EmbedResult(
                    ref, "insufficient_speech", None, None, vector.windows_used, _gender(vector)
                )
            )
        elif not _unit_norm(vector.vector):
            # The contract promises L2-normalised vectors and every cosine downstream assumes
            # it (numpy.dot read as raw cosine). Anything else is a fault, never written.
            logger.error("Embed: item %s came back with a non-unit vector", ref)
            out.append(EmbedResult(ref, "decode_error", None, None, int(vector.windows_used)))
        else:
            quality = float(vector.quality) if vector.HasField("quality") else None
            out.append(
                EmbedResult(
                    ref,
                    "ok",
                    tuple(vector.vector),
                    quality,
                    int(vector.windows_used),
                    _gender(vector),
                )
            )
    return out


def _gender(vector: pb.EmbedVector) -> EmbedGender | None:
    if not vector.HasField("gender"):
        return None
    gender = vector.gender
    return EmbedGender(gender.label, float(gender.confidence), int(gender.windows))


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
