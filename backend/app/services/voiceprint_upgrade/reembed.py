"""Re-embed one speaker for a ``low_quality`` review, at interactive priority.

The same three phases and the same per-file core as the run (``embed_file``): a short read
session, the engine call and the write with none open, the privacy re-check after the write. The
vector is written only if its quality reaches the floor again; otherwise the review stays open
(the UI says the voice is too unclear). A written vector closes the review as ``kept`` and the
speaker's profile is rebuilt through ``reconcile_speaker_impact``. Nothing here changes a label.
"""

from __future__ import annotations

import logging
from enum import StrEnum

from app.engine_client.embed import EmbedCallError
from app.engine_client.embed import Priority
from app.services import minio_service
from app.services.speaker_cleanup import SpeakerImpact
from app.services.speaker_cleanup import reconcile_speaker_impact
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
from app.services.voiceprint_upgrade.step_types import read_thresholds
from app.services.voiceprint_upgrade.vocab import ReviewResolution

logger = logging.getLogger(__name__)

DEADLINE_S = 120.0


class ReembedResult(StrEnum):
    """What the re-embed did (the task's return value; the API reads the review row)."""

    WRITTEN = "written"
    TOO_UNCLEAR = "too_unclear"
    NOT_ALLOWED = "not_allowed"
    MEDIA_MISSING = "media_missing"
    GONE = "gone"
    ENGINE_FAILED = "engine_failed"


def reembed_speaker(speaker_uuid: str, review_uuid: str) -> ReembedResult:
    """Re-embed one speaker from its current segments; close its review if the vector lands."""
    with _db.session_scope() as db:
        found = reads.speaker_by_uuid(db, speaker_uuid)
        if found is None:
            return ReembedResult.GONE
        speaker_id, file_id, _ = found
        file = reads.file_snapshot(db, file_id)
        speaker = reads.speaker_rows(db, [speaker_id]).get(speaker_id)
        segments = tuple(reads.speaker_segments(db, file_id, [speaker_id]))
        denied = file_denial(db, file_id)
        floor = read_thresholds(db).quality_floor
    if file is None or speaker is None:
        return ReembedResult.GONE
    if denied is not None:
        return ReembedResult.NOT_ALLOWED
    if not file.storage_path or minio_service.object_exists_and_size(file.storage_path) is None:
        return ReembedResult.MEDIA_MISSING
    plan = plan_file(FileInput(file, (speaker,), segments))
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
    except EmbedCallError as exc:
        logger.warning("Re-embed for review %s failed: %s", review_uuid, exc.status)
        return ReembedResult.ENGINE_FAILED
    if expected is None or fingerprint is None or fingerprint.model_revision != expected:
        logger.error("Re-embed for review %s refused: model revision mismatch", review_uuid)
        return ReembedResult.ENGINE_FAILED
    good = [r for r in results if r.status == "ok" and (r.quality is None or r.quality >= floor)]
    if not good or not write_vectors(plan, good).written:
        return ReembedResult.TOO_UNCLEAR
    with _db.session_scope() as db:
        still_there = speaker_id in reads.speaker_rows(db, [speaker_id])
        denied = file_denial(db, file_id)
    if not still_there or denied is not None:
        source_index.delete_v5_speakers([speaker.uuid])
        return ReembedResult.NOT_ALLOWED
    with _db.session_scope() as db:
        review = repo.get_review(db, review_uuid)
        if review is not None and review.resolved_at is None:
            repo.resolve_review(db, review.id, resolution=ReviewResolution.KEPT, user_id=None)
    if speaker.profile_id is not None:
        with _db.session_scope() as db:
            reconcile_speaker_impact(
                db, SpeakerImpact(owner_ids={file.user_id}, profile_ids={speaker.profile_id})
            )
    return ReembedResult.WRITTEN
