"""Speaker embedding updates when a transcript segment is manually reassigned.

When a segment moves to a different speaker, the target and the source are each re-embedded
from the segments they hold now (one ``ot-engine`` ``Embed`` call through
``voiceprint_upgrade.embed_file``: exact, where the old weighted add and inverse were an
approximation), and every profile / cluster centroid averaging either one is rebuilt. The
voiceprint extraction run after transcription lives in ``speaker_embedding_task``.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.celery import celery_app
from app.core.queues import GPUPriority
from app.core.task_policy import TransientTask
from app.db.session_utils import session_scope
from app.engine_client.embed import Priority
from app.engine_client.errors import EngineError
from app.engine_client.errors import Outcome
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.services.files.file_route_queries import get_file_by_id
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.privacy.gates import voiceprints_allowed
from app.services.voiceprint_upgrade import fingerprint as fp_check
from app.services.voiceprint_upgrade.embed_file import FileInput
from app.services.voiceprint_upgrade.embed_file import plan_file
from app.services.voiceprint_upgrade.embed_file import run_embed
from app.services.voiceprint_upgrade.embed_file import write_vectors
from app.services.voiceprint_upgrade.repository import worker_reads as reads

logger = logging.getLogger(__name__)

_INDEX_RETRY_COUNTDOWN_S = 30
#: gRPC deadline of the re-embed (a person just moved the segment).
_REEMBED_DEADLINE_S = 120.0
#: Engine failures worth another attempt (busy, draining, a deadline).
_ENGINE_RETRY_OUTCOMES = frozenset({Outcome.RETRY_LATER, Outcome.REQUEUE_INFRA, Outcome.RETRY_ONCE})


@celery_app.task(
    bind=True,
    name="update_speaker_embedding_on_reassignment",
    base=TransientTask,
    priority=GPUPriority.INTERACTIVE,
)
def update_speaker_embedding_on_reassignment(
    self: Any,
    segment_uuid: str,
    media_file_uuid: str,
    target_speaker_uuid: str,
    source_speaker_uuid: str | None,
    user_id: int,
) -> dict[str, Any]:
    """Re-embed the target and the source speaker from their current segments.

    The segment has already moved in the database, so each speaker's voiceprint is computed
    again from the segments it holds now (the §1.4 window rule, one engine ``Embed`` call for
    both), and every profile / cluster centroid averaging either one is rebuilt.

    Args:
        self: The bound Celery task instance.
        segment_uuid: UUID of the reassigned transcript segment
        media_file_uuid: UUID of the media file containing the segment
        target_speaker_uuid: UUID of the speaker that received the segment
        source_speaker_uuid: UUID of the speaker that lost the segment (or None if orphan-deleted)
        user_id: ID of the user who owns the data
    """
    try:
        # Phase 1 — read (DB only, short). Returns plain data; the ORM objects
        # must not outlive this call or their lazy loads would reopen a
        # transaction inside the engine call below.
        plan = _load_reassignment_plan(segment_uuid, target_speaker_uuid, source_speaker_uuid)
        if "skip" in plan:
            skipped: dict[str, Any] = plan["skip"]
            return skipped

        # Phase 2 — the engine call and the OpenSearch write. NO DB session is held here.
        refused = _reembed_speakers(plan["embed_input"], segment_uuid)
        if refused is not None:
            return refused

        # Phase 3 — every aggregate averaging the shifted voiceprints, in its own session.
        residual = _rebuild_affected_aggregates(plan)
        if residual:
            return {
                "status": "partial",
                "target_speaker_uuid": target_speaker_uuid,
                "cleanup_residual_stages": sorted({str(r["stage"]) for r in residual}),
            }

        logger.info(
            f"Successfully updated embeddings after segment {segment_uuid} "
            f"reassignment to speaker {target_speaker_uuid}"
        )
        return {"status": "success", "target_speaker_uuid": target_speaker_uuid}

    except (OpenSearchUnavailableError, EngineError) as e:
        # Nothing reached the index for this attempt; the re-embed is idempotent (documents
        # are keyed by speaker uuid), so the next attempt simply computes it again.
        retryable = not isinstance(e, EngineError) or e.outcome in _ENGINE_RETRY_OUTCOMES
        if retryable and self.request.retries < self.max_retries:
            countdown = getattr(e, "retry_after_s", None) or (
                _INDEX_RETRY_COUNTDOWN_S * 2**self.request.retries
            )
            logger.warning(
                "Voiceprint re-embed for segment %s not done (%s); retry in %ss",
                segment_uuid,
                getattr(e, "status", type(e).__name__),
                countdown,
            )
            raise self.retry(exc=e, countdown=countdown) from e
        logger.error("Voiceprint re-embed for segment %s failed", segment_uuid)
        raise
    except Exception:
        # Task boundary: record the traceback and re-raise so Celery marks the task failed.
        logger.exception("Error updating speaker embedding on reassignment")
        raise


def _reembed_speakers(data: FileInput, label: str) -> dict[str, Any] | None:
    """Embed the plan's speakers from their current segments and write the vectors.

    Returns the task's result when nothing could be written for a reason that is not a
    failure, else ``None``. A speaker left with no usable window keeps its stored vector
    (there is no audio to compute a new one from).

    Raises:
        EngineError: The engine refused or failed the call.
        OpenSearchUnavailableError: The index did not take the write.
    """
    plan = plan_file(data)
    for speaker in plan.no_windows:
        logger.info("Speaker %s has no usable speech left; its voiceprint is kept", speaker.uuid)
    if not plan.items:
        return {"status": "skipped", "reason": "no_usable_speech"}
    expected = fp_check.expected_revision(label)
    results, fingerprint = run_embed(
        plan,
        priority=Priority.INTERACTIVE,
        job_id=f"reassign:{label}",
        deadline_s=_REEMBED_DEADLINE_S,
    )
    if expected is None or fingerprint is None or fingerprint.model_revision != expected:
        # Vectors of two model revisions never share speakers_v5 (plan section 1.3).
        logger.error("Re-embed for segment %s refused: model revision mismatch", label)
        return {"status": "skipped", "reason": "engine_model_changed"}
    outcome = write_vectors(
        plan, [r for r in results if r.status == "ok"], model_revision=fingerprint.model_revision
    )
    if outcome.failed:
        raise OpenSearchUnavailableError("the voiceprint index did not take the re-embed")
    return None


def _load_reassignment_plan(
    segment_uuid: str, target_speaker_uuid: str, source_speaker_uuid: str | None
) -> dict:
    """Read phase for ``update_speaker_embedding_on_reassignment``.

    Returns plain data only. A ``skip`` key carries the early-return result for
    the guard paths (missing rows, races, too-short segments).
    """
    from app.services.access.uuid_helpers import get_by_uuid

    with session_scope() as db:
        segment = get_by_uuid(db, TranscriptSegment, segment_uuid)
        if not segment:
            logger.warning(f"Segment {segment_uuid} not found, skipping embedding update")
            return {"skip": {"status": "skipped", "reason": "segment_not_found"}}

        target_speaker = get_by_uuid(db, Speaker, target_speaker_uuid)
        if not target_speaker:
            logger.warning(
                f"Target speaker {target_speaker_uuid} not found, skipping embedding update"
            )
            return {"skip": {"status": "skipped", "reason": "target_speaker_not_found"}}

        # Guard against race conditions: verify segment still belongs to target speaker
        if segment.speaker_id != target_speaker.id:
            logger.info(
                f"Segment {segment_uuid} no longer belongs to speaker {target_speaker_uuid} "
                f"(race condition), skipping"
            )
            return {"skip": {"status": "skipped", "reason": "segment_reassigned"}}

        # Skip segments shorter than 0.5s (unreliable embeddings)
        duration = float(segment.end_time) - float(segment.start_time)
        if duration < 0.5:
            logger.info(
                f"Segment {segment_uuid} too short ({duration:.2f}s), skipping embedding update"
            )
            return {"skip": {"status": "skipped", "reason": "segment_too_short"}}

        media_file = get_file_by_id(db, segment.media_file_id)
        if not media_file:
            logger.error(f"Media file not found for segment {segment_uuid}")
            return {"skip": {"status": "error", "reason": "media_file_not_found"}}

        # Moving a segment shifts a stored voiceprint, and taking one back out of the source is
        # a voiceprint write too: with the policy off for the file's owner and organization
        # neither happens (the DB reassignment itself has already committed).
        if not voiceprints_allowed(int(media_file.id), db):
            logger.info(
                f"Voiceprints are off by policy for file {media_file.id}; "
                f"skipping the embedding update for segment {segment_uuid}"
            )
            return {"skip": {"status": "skipped", "reason": "voiceprints_disabled_by_policy"}}

        from app.services.speakers.speaker_cleanup import clusters_holding_speakers

        affected_profile_ids: set[int] = set()
        if target_speaker.profile_id:
            affected_profile_ids.add(int(target_speaker.profile_id))
        affected_speaker_ids = {int(target_speaker.id)}

        speaker_ids = [int(target_speaker.id)]
        if source_speaker_uuid:
            source_speaker = get_by_uuid(db, Speaker, source_speaker_uuid)
            if source_speaker:
                speaker_ids.append(int(source_speaker.id))
                affected_speaker_ids.add(int(source_speaker.id))
                if source_speaker.profile_id:
                    affected_profile_ids.add(int(source_speaker.profile_id))

        file = reads.file_snapshot(db, int(media_file.id))
        if file is None:
            return {"skip": {"status": "error", "reason": "media_file_not_found"}}
        speakers = reads.speaker_rows(db, speaker_ids)
        return {
            "duration": duration,
            "embed_input": FileInput(
                file,
                tuple(speakers[i] for i in speaker_ids if i in speakers),
                tuple(reads.speaker_segments(db, file.id, speaker_ids)),
            ),
            "affected_profile_ids": affected_profile_ids,
            # The target's voiceprint shifts below, and every centroid that averages it
            # shifts with it (issue #1233); read here, while the rows are at hand.
            "affected_cluster_uuids": clusters_holding_speakers(db, affected_speaker_ids),
            "owner_id": int(target_speaker.user_id),
        }


def _rebuild_affected_aggregates(plan: dict) -> list[dict]:
    """Rebuild every centroid and profile embedding that averages a shifted voiceprint.

    A reassignment moves the target's voiceprint (drift, not removal): its profile's
    embedding and the centroid of every cluster holding it, or the source, still carry
    the old vector until rebuilt (issue #1233). ``speaker_cleanup`` is the one rebuild
    path, and it returns, rather than swallows, what it could not rebuild (it also logs
    it at ERROR).

    Takes plain data and opens its own short session rather than borrowing the
    caller's, so it cannot extend a transaction that spans slow work.
    """
    from app.services.speakers.speaker_cleanup import SpeakerImpact
    from app.services.speakers.speaker_cleanup import reconcile_speaker_impact

    impact = SpeakerImpact(
        owner_ids={int(plan["owner_id"])},
        cluster_uuids=set(plan["affected_cluster_uuids"]),
        profile_ids=set(plan["affected_profile_ids"]),
    )
    if impact.is_empty():
        return []
    with session_scope() as db:
        return reconcile_speaker_impact(db, impact)
