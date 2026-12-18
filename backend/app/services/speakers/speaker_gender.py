"""Speaker gender: the engine classifies, this module asks and stores.

The wav2vec2 gender model runs in ``ot-engine`` (``Embed`` with ``request_gender``, or the
diarization job's ``speaker_gender`` for a fresh transcription); Python holds no model. The
engine applies the window policy itself (merge, the five longest, a centre crop to its clip cap)
and returns one verdict per speaker: the winning label and its summed probability over the clips
that voted (``ot-engine-diar`` ``gender::vote``), which is what ``attribute_confidence`` stores.

The privacy gates (``privacy.gender_inference_enabled``, the user's setting, the organisation's
policy; ``services/speaker_attribute_settings``) stay with the callers and are checked BEFORE
:func:`classify_speakers`: gender is biometric data and is never requested when a gate is off.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.engine_client.embed import EmbedItem
from app.engine_client.embed import Priority
from app.engine_client.embed import embed_items
from app.services.voiceprint_upgrade.embed_file import select_windows

logger = logging.getLogger(__name__)

#: The only labels the engine's model emits; anything else is dropped, not stored.
GENDER_LABELS = frozenset({"male", "female"})

#: gRPC deadline of one file's call (the wav2vec2 pass is a few seconds per speaker).
GENDER_DEADLINE_S = 300.0


@dataclass(frozen=True)
class GenderVerdict:
    """One speaker's verdict: ``confidence`` is 0 to 1."""

    label: str
    confidence: float


def classify_speakers(
    *,
    bucket: str,
    key: str,
    audio_stream_index: int | None,
    segments: Iterable[tuple[int, float, float]],
    priority: Priority,
    job_id: str,
    deadline_s: float = GENDER_DEADLINE_S,
) -> dict[int, GenderVerdict]:
    """One ``Embed`` call for a stored recording: a verdict per speaker the engine could classify.

    Args:
        bucket: Object-store bucket of the media.
        key: Object key (the file's ``storage_path``).
        audio_stream_index: The stream the speakers were heard on; ``None`` for the default.
        segments: ``(speaker_id, start_s, end_s)`` for every transcript segment of the file.
        priority: ``BACKFILL`` for a bulk migration, ``INTERACTIVE`` for a single file's task.
        job_id: Logged with the call.
        deadline_s: The gRPC deadline of the call.

    Returns:
        ``{speaker_id: verdict}``. A speaker with no window long enough, or one the engine
        could not classify, is absent; no engine call is made when no speaker has a window.

    Raises:
        EngineError: The engine refused or failed the call (``EngineBusyError`` means try
            again later, ``EngineFeatureMissingError`` that the engine has no gender model).
    """
    windows = select_windows(segments)
    if not windows:
        return {}
    items = [EmbedItem(str(speaker_id), tuple(spans)) for speaker_id, spans in windows.items()]
    results, _ = embed_items(
        bucket=bucket,
        key=key,
        audio_stream_index=audio_stream_index,
        items=items,
        priority=priority,
        job_id=job_id,
        deadline_s=deadline_s,
        request_gender=True,
    )
    verdicts: dict[int, GenderVerdict] = {}
    for result in results:
        gender = result.gender
        if gender is None:
            continue
        if gender.label not in GENDER_LABELS:
            logger.warning(
                "Unexpected gender label %r from the engine for speaker_id=%s: not stored",
                gender.label,
                result.ref,
            )
            continue
        verdicts[int(result.ref)] = GenderVerdict(gender.label, gender.confidence)
    return verdicts


def store_verdicts(
    speakers: Collection[Any],
    verdicts: Mapping[int, GenderVerdict],
    *,
    now: datetime,
    clear_unclassified: bool = False,
) -> int:
    """Write verdicts onto ``speakers`` and stamp every one of them as attempted.

    Stamping ``attributes_predicted_at`` on a speaker with no verdict keeps the migration
    tasks from reprocessing it forever. ``clear_unclassified`` is the migration's rule: a
    speaker the engine could not classify ends with no gender and confidence 0.0 rather than
    keeping an earlier value.

    Returns:
        The number of speakers that received a verdict.
    """
    stored = 0
    for speaker in speakers:
        verdict = verdicts.get(int(speaker.id))
        if verdict is not None:
            speaker.predicted_gender = verdict.label
            speaker.predicted_age_range = None
            speaker.attribute_confidence = {"gender": round(verdict.confidence, 3)}
            stored += 1
        elif clear_unclassified:
            speaker.predicted_gender = None
            speaker.predicted_age_range = None
            speaker.attribute_confidence = {"gender": 0.0}
        speaker.attributes_predicted_at = now
    return stored
