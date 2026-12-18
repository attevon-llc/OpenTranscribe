"""The voiceprint stage's one interface.

A stored recording + speaker turns in, one vector per speaker out.

Voiceprints are always computed on THIS server, whichever detector produced the speaker
turns (local engine, a transcription vendor, pyannote.ai; issue #1225, plan C6). Every
combination that needs vectors computed after the fact goes through
:func:`get_voiceprint_extractor`; the result is matched against profiles and clusters by
code that never knows which implementation produced it.

Since v0.8.0 the implementation is ``ot-engine``'s ``Embed`` (pyannote community-1, the D2
pinned export; plan Wave E §7.3 item 2), so:

* input: an :class:`AudioSource` (the object-store bucket and key of the file, and its audio
  stream), because the engine reads object storage itself, and a sequence of
  :class:`SpeakerTurn` ``(speaker label, start s, end s)``. There is no scratch WAV: the
  download and transcode existed only for the in-process model;
* windows: the §1.4 rule (``voiceprint_upgrade.embed_file.select_windows``, the one place it is
  applied; the engine fits each window to its model and pools them);
* output: :class:`Voiceprints`, one L2-normalised 256-d community-1 vector per speaker label
  that had usable speech, the engine's model fingerprint, and ``backend="ot-engine"``.

Nothing about a database, a speaker id, or Python objects crosses this boundary. A failed call
raises the typed ``engine_client.errors.EngineError`` (its ``outcome`` says retry or fail).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core.embedding_models import SPEAKER_EMBEDDING_DIMENSION
from app.engine_client.embed import EmbedFingerprint
from app.engine_client.embed import EmbedItem
from app.engine_client.embed import Priority
from app.engine_client.embed import embed_items
from app.services.voiceprint_upgrade.embed_file import select_windows

logger = logging.getLogger(__name__)

#: The runtime name recorded in the file's provenance.
ENGINE_BACKEND = "ot-engine"
#: gRPC deadline of one extraction (a person is usually waiting on the result).
EXTRACT_DEADLINE_S = 300.0


@dataclass(frozen=True)
class AudioSource:
    """Where the engine reads the recording: object-store bucket, key, and audio stream."""

    bucket: str
    key: str
    audio_stream_index: int | None = None


@dataclass(frozen=True)
class SpeakerTurn:
    """One stretch of audio attributed to one speaker label."""

    speaker: str
    start: float
    end: float


@dataclass(frozen=True)
class Voiceprints:
    """Per-speaker vectors (label -> L2-normalised floats), their width and model.

    ``backend`` names the runtime that computed them, for the file's provenance record.
    ``fingerprint`` is the engine's model fingerprint; every speaker-index write checks it
    against ``speakers_v5`` ``_meta.model_revision`` (``None`` only when no call was made).
    """

    vectors: dict[str, list[float]]
    dims: int
    model: str
    backend: str | None = None
    fingerprint: EmbedFingerprint | None = None


class VoiceprintExtractor(Protocol):
    """Anything that turns a stored recording plus speaker turns into per-speaker vectors."""

    def extract(self, source: AudioSource, turns: Sequence[SpeakerTurn]) -> Voiceprints:
        """Vectors for every speaker in ``turns`` that had usable audio."""
        ...


class EngineVoiceprintExtractor:
    """``ot-engine`` ``Embed`` at ``INTERACTIVE`` priority: one call per recording."""

    def extract(self, source: AudioSource, turns: Sequence[SpeakerTurn]) -> Voiceprints:
        """One ``Embed`` call with every speaker of the recording as an item.

        Raises:
            EngineError: The engine refused or failed the call.
        """
        windows = select_windows((t.speaker, t.start, t.end) for t in turns)
        items = [EmbedItem(label, tuple(spans)) for label, spans in sorted(windows.items())]
        if not items:
            return Voiceprints({}, SPEAKER_EMBEDDING_DIMENSION, "", ENGINE_BACKEND)
        results, fingerprint = embed_items(
            bucket=source.bucket,
            key=source.key,
            audio_stream_index=source.audio_stream_index,
            items=items,
            priority=Priority.INTERACTIVE,
            job_id=f"voiceprints:{uuid.uuid4().hex}",
            deadline_s=EXTRACT_DEADLINE_S,
        )
        vectors = {
            r.ref: list(r.vector) for r in results if r.status == "ok" and r.vector is not None
        }
        skipped = len(results) - len(vectors)
        if skipped:
            logger.info("Embed: %d of %d speakers had no usable speech", skipped, len(results))
        return Voiceprints(
            vectors=vectors,
            dims=SPEAKER_EMBEDDING_DIMENSION,
            model=fingerprint.model_revision,
            backend=ENGINE_BACKEND,
            fingerprint=fingerprint,
        )


def get_voiceprint_extractor() -> VoiceprintExtractor:
    """The voiceprint extractor this deployment uses."""
    return EngineVoiceprintExtractor()
