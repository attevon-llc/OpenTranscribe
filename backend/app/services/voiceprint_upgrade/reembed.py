"""Re-embed one speaker for a ``low_quality`` review, at interactive priority.

The same three phases and the same per-file core as the run (``embed_file``): a short read
session, the engine call and the write with none open, then the same checks again after the
write. Nothing here changes a label.

The gate (privacy invariants P2 and P3, applied to the review queue):

* the review must be OPEN, of kind ``low_quality``, and name THIS speaker. A purge or erasure
  closes the subject's reviews (``void_open_reviews_of_*``), so an erased voice cannot come back
  through an old review;
* the speaker row still exists, the file's consent is not declined and the privacy policy allows
  voiceprints for the file (``embed_phase.file_denial``, the run's own check);
* while any legacy speaker index still exists, the speaker's legacy document must still be in one
  of them (an erasure deletes it there): the run's erasure check;
* after the write, all of the above again; a speaker that now fails has its new document deleted.

The vector is written only if its quality reaches the floor; an answer without a quality figure
is below it (fail closed, as in the run). Otherwise the review stays open (the UI says the voice
is too unclear). A written vector closes the review as ``kept`` and the speaker's profile is
rebuilt through ``reconcile_speaker_impact``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

import app.services.storage.objects as objects_minio_service
from app.engine_client.embed import Priority
from app.engine_client.errors import EngineError
from app.services.speakers.speaker_cleanup import SpeakerImpact
from app.services.speakers.speaker_cleanup import reconcile_speaker_impact
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import fingerprint as fp_check
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade import source_index
from app.services.voiceprint_upgrade.embed_file import FileInput
from app.services.voiceprint_upgrade.embed_file import plan_file
from app.services.voiceprint_upgrade.embed_file import run_embed
from app.services.voiceprint_upgrade.embed_file import write_vectors
from app.services.voiceprint_upgrade.embed_phase import file_denial
from app.services.voiceprint_upgrade.repository import worker_reads as reads
from app.services.voiceprint_upgrade.repository.worker_reads import FileSnapshot
from app.services.voiceprint_upgrade.repository.worker_reads import SpeakerRow
from app.services.voiceprint_upgrade.step_types import read_thresholds
from app.services.voiceprint_upgrade.vocab import ReviewReason
from app.services.voiceprint_upgrade.vocab import ReviewResolution

logger = logging.getLogger(__name__)

DEADLINE_S = 120.0


class ReembedResult(StrEnum):
    """What the re-embed did (the task's return value; the API reads the review row)."""

    WRITTEN = "written"
    TOO_UNCLEAR = "too_unclear"
    REFUSED = "refused"
    NOT_ALLOWED = "not_allowed"
    MEDIA_MISSING = "media_missing"
    GONE = "gone"
    ENGINE_FAILED = "engine_failed"


@dataclass(frozen=True)
class _Gate:
    """Plain data from the read session, when the review and the speaker pass the DB checks."""

    review_id: int
    file: FileSnapshot
    speaker: SpeakerRow
    segments: tuple[tuple[int, float, float], ...]
    floor: float


def _read_gate(speaker_uuid: str, review_uuid: str) -> _Gate | ReembedResult:
    """The database half of the gate, in one short session."""
    with _db.session_scope() as db:
        review = repo.get_review(db, review_uuid)
        if review is None:
            return ReembedResult.GONE
        if (
            review.resolved_at is not None
            or review.reason != ReviewReason.LOW_QUALITY.value
            or review.speaker_uuid != str(speaker_uuid)
        ):
            return ReembedResult.REFUSED
        file = reads.file_snapshot(db, review.media_file_id)
        speaker = reads.speaker_rows(db, [review.speaker_id]).get(review.speaker_id)
        if file is None or speaker is None:
            return ReembedResult.GONE
        if file_denial(db, file.id) is not None:
            return ReembedResult.NOT_ALLOWED
        return _Gate(
            review_id=review.id,
            file=file,
            speaker=speaker,
            segments=tuple(reads.speaker_segments(db, file.id, [speaker.id])),
            floor=read_thresholds(db).quality_floor,
        )


def _erased_from_legacy(speaker_uuid: str) -> bool:
    """While a legacy index exists, the speaker's legacy document must still be there."""
    legacy = source_index.present_legacy_indices()
    if not legacy:
        return False
    return not any(source_index.existing_ids(index, [speaker_uuid]) for index in legacy)


def _gate(speaker_uuid: str, review_uuid: str) -> _Gate | ReembedResult:
    """The whole gate: the database half, then the index half with no session open."""
    gate = _read_gate(speaker_uuid, review_uuid)
    if isinstance(gate, _Gate) and _erased_from_legacy(gate.speaker.uuid):
        return ReembedResult.NOT_ALLOWED
    return gate


def reembed_speaker(speaker_uuid: str, review_uuid: str) -> ReembedResult:
    """Re-embed one speaker from its current segments; close its review if the vector lands."""
    gate = _gate(speaker_uuid, review_uuid)
    if not isinstance(gate, _Gate):
        return gate
    file, speaker = gate.file, gate.speaker
    if (
        not file.storage_path
        or objects_minio_service.object_exists_and_size(file.storage_path) is None
    ):
        return ReembedResult.MEDIA_MISSING
    plan = plan_file(FileInput(file, (speaker,), gate.segments))
    if not plan.items:
        return ReembedResult.TOO_UNCLEAR
    expected = fp_check.expected_revision(review_uuid)
    try:
        results, fingerprint = run_embed(
            plan,
            priority=Priority.INTERACTIVE,
            job_id=f"vpu-review:{review_uuid}",
            deadline_s=DEADLINE_S,
        )
    except EngineError as exc:
        logger.warning("Re-embed for review %s failed: %s", review_uuid, exc.status)
        return ReembedResult.ENGINE_FAILED
    if expected is None or fingerprint is None or fingerprint.model_revision != expected:
        logger.error("Re-embed for review %s refused: model revision mismatch", review_uuid)
        return ReembedResult.ENGINE_FAILED
    good = [
        r for r in results if r.status == "ok" and r.quality is not None and r.quality >= gate.floor
    ]
    if not good or not write_vectors(plan, good, model_revision=expected).written:
        return ReembedResult.TOO_UNCLEAR
    # P3: an erasure, a purge or a policy change that raced the call wins.
    after = _gate(speaker_uuid, review_uuid)
    if not isinstance(after, _Gate):
        source_index.delete_v5_speakers([speaker.uuid])
        return ReembedResult.NOT_ALLOWED
    with _db.session_scope() as db:
        repo.resolve_review(db, gate.review_id, resolution=ReviewResolution.KEPT, user_id=None)
    if speaker.profile_id is not None:
        with _db.session_scope() as db:
            reconcile_speaker_impact(
                db, SpeakerImpact(owner_ids={file.user_id}, profile_ids={speaker.profile_id})
            )
    return ReembedResult.WRITTEN
