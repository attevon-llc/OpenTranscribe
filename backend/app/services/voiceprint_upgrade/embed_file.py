"""The one per-file re-embed: plan the windows, call the engine, write the vectors, re-check.

Plain functions over plain data, none of which takes a ``Session``: the caller reads what
:class:`FileInput` needs in a short session, closes it, and only then calls :func:`run_embed`
and :func:`write_vectors` (``app/tasks/CLAUDE.md``, the session-lifetime rule). LE-D's extractor
and the review queue's re-embed reuse the same three steps.

* The windows are the §1.4 rule (:func:`select_windows`, the one place it is applied, which
  the engine voiceprint extractor reuses), built from the existing helpers of
  ``services/audio_segment_utils``; the engine fits each window to its model.
* Writes go through ``bulk_add_speaker_embeddings_v4`` (the version-neutral bulk writer, which
  targets ``speakers_v5``), so every document passes ``assert_voiceprint_write_allowed`` with its
  ``media_file_id`` and the file-consent check (privacy invariant P5), and gets the availability
  stamp (P6). Documents are keyed by speaker uuid, so a repeated write overwrites.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from app.core.config import settings
from app.core.constants.speakers import SPEAKER_SHORT_SEGMENT_MIN_DURATION
from app.engine_client.embed import EmbedFingerprint
from app.engine_client.embed import EmbedItem
from app.engine_client.embed import EmbedResult
from app.engine_client.embed import Priority
from app.engine_client.embed import embed_items
from app.services.voiceprint_upgrade.audio_segment_utils import group_segments_by_speaker
from app.services.voiceprint_upgrade.audio_segment_utils import merge_adjacent_segments
from app.services.voiceprint_upgrade.audio_segment_utils import select_top_segments
from app.services.voiceprint_upgrade.repository.worker_reads import FileSnapshot
from app.services.voiceprint_upgrade.repository.worker_reads import SpeakerRow

logger = logging.getLogger(__name__)

#: Most windows sent per speaker (the §1.4 rule's ``max_segments``).
MAX_WINDOWS_PER_SPEAKER = 5


@dataclass(frozen=True)
class FileInput:
    """Everything the no-session phase needs: the file, its speakers, their segments."""

    file: FileSnapshot
    speakers: tuple[SpeakerRow, ...]
    segments: tuple[tuple[int, float, float], ...]


@dataclass(frozen=True)
class EmbedPlan:
    """The items to send, and the speakers with no usable window (no vector is possible)."""

    file: FileSnapshot
    items: tuple[EmbedItem, ...]
    speakers: dict[str, SpeakerRow]
    no_windows: tuple[SpeakerRow, ...]


def select_windows[Label: (int, str)](
    segments: Iterable[tuple[Label, float, float]],
) -> dict[Label, list[tuple[float, float]]]:
    """``{speaker: [(start, end), ...]}`` by the §1.4 rule (group, merge, top 5 >= min).

    ``speaker`` is whatever key the caller uses (a speaker id here, a turn label in the
    engine extractor); this is the one place the window rule is applied.
    """
    labels: dict[str, Label] = {}
    rows: list[dict[str, Any]] = []
    for label, start, end in segments:
        labels.setdefault(str(label), label)
        rows.append({"speaker": str(label), "start": start, "end": end})
    order = list(labels)
    grouped = group_segments_by_speaker(rows, {key: i for i, key in enumerate(order)})
    out: dict[Label, list[tuple[float, float]]] = {}
    for index, speaker_segments in grouped.items():
        selected = select_top_segments(
            merge_adjacent_segments(speaker_segments),
            min_duration=SPEAKER_SHORT_SEGMENT_MIN_DURATION,
            max_segments=MAX_WINDOWS_PER_SPEAKER,
        )
        if selected:
            out[labels[order[index]]] = [(float(s["start"]), float(s["end"])) for s in selected]
    return out


def plan_file(data: FileInput) -> EmbedPlan:
    """One item per speaker that has a usable window; the rest are listed in ``no_windows``."""
    windows = select_windows(data.segments)
    items: list[EmbedItem] = []
    no_windows: list[SpeakerRow] = []
    for speaker in data.speakers:
        spans = windows.get(speaker.id)
        if spans:
            items.append(EmbedItem(speaker.uuid, tuple(spans)))
        else:
            no_windows.append(speaker)
    return EmbedPlan(
        file=data.file,
        items=tuple(items),
        speakers={s.uuid: s for s in data.speakers},
        no_windows=tuple(no_windows),
    )


def run_embed(
    plan: EmbedPlan,
    *,
    priority: Priority,
    job_id: str,
    deadline_s: float,
) -> tuple[list[EmbedResult], EmbedFingerprint | None]:
    """Call the engine once for the file's items (no session may be open).

    Returns ``([], None)`` when no speaker has a usable window, without calling the engine.

    Raises:
        EngineError: The engine refused or failed the call.
    """
    if not plan.items:
        return [], None
    return embed_items(
        bucket=settings.MEDIA_BUCKET_NAME,
        key=plan.file.storage_path,
        audio_stream_index=plan.file.audio_stream_index,
        items=plan.items,
        priority=priority,
        job_id=job_id,
        deadline_s=deadline_s,
    )


@dataclass
class WriteOutcome:
    """What the bulk write did, by speaker uuid."""

    written: set[str] = field(default_factory=set)
    #: Not written by the privacy backstop (policy or consent): never retried.
    refused: set[str] = field(default_factory=set)
    #: OpenSearch failed the document or the request: retried next time.
    failed: set[str] = field(default_factory=set)


#: ``(docs, *, model_revision) -> bulk response``.
BulkWriter = Callable[..., dict[str, Any] | None]


def _default_writer(
    docs: list[dict[str, Any]], *, model_revision: str | None
) -> dict[str, Any] | None:
    from app.services.opensearch_service.speaker_write import bulk_add_speaker_embeddings_v4

    return bulk_add_speaker_embeddings_v4(docs, model_revision=model_revision)


def write_vectors(
    plan: EmbedPlan,
    results: Sequence[EmbedResult],
    *,
    model_revision: str,
    writer: BulkWriter | None = None,
) -> WriteOutcome:
    """Bulk-write the ``ok`` results of ``plan`` (one request); no session may be open.

    ``model_revision`` is the engine fingerprint's: the writer refuses the batch when it is
    not the model ``speakers_v5`` holds (``opensearch_service.speaker_space``).

    A document the writer leaves out of its response was refused by the privacy backstop; a
    response item with an error, or no response at all, is a failure to retry.
    """
    outcome = WriteOutcome()
    docs: list[dict[str, Any]] = []
    for result in results:
        speaker = plan.speakers.get(result.ref)
        if speaker is None or result.status != "ok" or result.vector is None:
            continue
        docs.append(
            {
                "speaker_uuid": speaker.uuid,
                "speaker_id": speaker.id,
                "user_id": plan.file.user_id,
                "organization_id": plan.file.organization_id,
                "media_file_id": plan.file.id,
                "name": speaker.name,
                "display_name": speaker.display_name,
                "profile_id": speaker.profile_id,
                "profile_uuid": speaker.profile_uuid,
                "embedding": list(result.vector),
            }
        )
    if not docs:
        return outcome
    response = (writer or _default_writer)(docs, model_revision=model_revision)
    asked = {d["speaker_uuid"] for d in docs}
    if response is None:
        # None is both "every entry refused" and "the request failed"; retrying is the safe
        # reading: a refused entry is refused again, a failed one gets written.
        outcome.failed = asked
        return outcome
    for item in response.get("items", []):
        body: dict[str, Any] = next(iter(item.values()), {})
        doc_id = str(body.get("_id"))
        if doc_id not in asked:
            continue
        if body.get("error") or int(body.get("status", 500)) >= 300:
            outcome.failed.add(doc_id)
        else:
            outcome.written.add(doc_id)
    outcome.refused = asked - outcome.written - outcome.failed
    return outcome
