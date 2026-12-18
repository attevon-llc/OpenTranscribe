"""Celery task for search indexing after transcription completion."""

import logging
import time
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.exc import SQLAlchemyError

from app.core import stage_timing
from app.core.celery import celery_app
from app.core.enums import PostProcessingTask
from app.core.queues import EmbeddingPriority
from app.core.queues import UtilityPriority
from app.core.task_policy import OneShotTask
from app.core.task_policy import TransientTask
from app.services.files.post_processing_status import tracks_post_processing
from app.services.search.chunk_index_topology import all_alias
from app.services.search.file_index_metadata import FileIndexMetadata
from app.utils import benchmark_timing

logger = logging.getLogger(__name__)


def resolve_chunk_speaker_name(speaker: Any, *, voiceprint_names: bool) -> str:
    """The chunk-index writer's speaker-label resolution.

    Delegates to :func:`~app.utils.speaker_labels.canonical_speaker_label` — the
    SINGLE home for this resolution — rather than the ad hoc
    ``display_name or name or "Unknown"`` chain this writer used to run
    inline. That chain emitted a bare ``"Unknown"`` for an unresolved segment
    while ``file_facts`` wrote ``"Unknown Speaker"`` and ``files/crud.py``
    wrote lowercase ``"Unknown speaker"`` — a THIRD spelling of "nobody was
    attributed here" in the one plane a `terms(speaker)` search filter reads.
    It also never looked at a confident LLM/embedding suggestion, so a speaker
    the digest/facts planes already named from ``suggested_name`` still
    indexed under the raw diarization label here.

    A pure function (no I/O) so it is directly testable and directly reused —
    see this module's own docstring note and
    ``tests/unit/test_canonical_speaker_label.py``'s cross-plane agreement
    tests, which import and call this exact function rather than a copy of
    its logic.

    Args:
        speaker: The segment's linked ``Speaker`` ORM row (or any object with
            the same four attributes), or ``None`` for an unresolved segment.
        voiceprint_names: The FILE's voiceprint decision, resolved once by the caller
            (``privacy.gates.voiceprints_allowed``; unreadable = False). False leaves a name
            a voiceprint made out of the label (#1280). Required, so a caller cannot forget.

    Returns:
        The canonical display label. Never the bare ``"Unknown"`` this writer
        used to emit for an unattributed segment.
    """
    from app.services.privacy.redact_view import canonical_speaker_label_for_row
    from app.utils.speaker_labels import canonical_speaker_label

    if speaker is None:
        return canonical_speaker_label(None)
    return canonical_speaker_label_for_row(speaker, voiceprint_names=voiceprint_names)


class FileGoneError(ValueError):
    """The file was deleted before it could be indexed: nothing to retry."""


@celery_app.task(
    bind=True,
    name="index_transcript_search",
    base=TransientTask,
    priority=EmbeddingPriority.PIPELINE_CRITICAL,
    # The real budget is horizon-based (see index_retry.max_retry_attempts) and is passed to
    # self.retry() per attempt; this is only the fallback for a direct .retry() call.
    max_retries=3,
    default_retry_delay=30,
)
@stage_timing.stage("search_indexing")
@tracks_post_processing(PostProcessingTask.SEARCH_INDEXING, file_param="file_id")
def index_transcript_search_task(
    self: Any,
    file_id: int,
    file_uuid: str,
    user_id: int,
    pipeline_task_id: str | None = None,
) -> dict[str, Any]:
    """Index a transcript in OpenSearch as a tracked Celery task.

    Creates a Task database record for visibility in the file status modal.
    Loads transcript segments from PostgreSQL and indexes them with embeddings.

    Args:
        file_id: Media file integer ID.
        file_uuid: Media file UUID string.
        user_id: Owner user ID.

    Returns:
        Dict with indexing stats and timing.
    """
    from sqlalchemy.orm import joinedload

    from app.db.session_utils import get_refreshed_object
    from app.db.session_utils import session_scope
    from app.models.media import MediaFile
    from app.models.transcript_segment import TranscriptSegment
    from app.services.jobs.task_status import create_task_record
    from app.services.jobs.task_status import update_task_status
    from app.services.search.index_inputs import read_index_inputs
    from app.services.search.index_inputs import requeue_if_inputs_moved
    from app.services.search.indexing_service import TranscriptIndexingService

    task_id = self.request.id
    logger.info(f"Search indexing task {task_id} started for file {file_uuid}")

    # Re-verify the neural pipeline before stamping provenance on anything (#437).
    #
    # `_neural_pipeline_verified` is a permanent process latch with NO TTL — unlike
    # its `hybrid_search_service` neighbours, which expire in 30 s/120 s — and it
    # caches the embedding-model LABEL alongside it. The two existing reset points
    # do not reach this process: `model_switch` resets the API process and
    # `reindex_task` resets whichever worker runs `reindex_transcripts`, which is
    # routed to the CPU queue. THIS task is routed to `CeleryQueues.EMBEDDING`
    # (`core/celery.py`), i.e. the separate search-indexer container, and nothing
    # reset it there.
    #
    # So after an embedding-model switch, a newly transcribed file was stamped with
    # the OLD model name while the cluster's ingest pipeline embedded it with the
    # NEW one. `survey_embedding_models()` then reported `MIXED VECTOR SPACE` and
    # told the operator to reindex a corpus that was in fact uniform — the exact
    # cry-wolf failure `embedding_provenance`'s own docstring warns about. It
    # self-healed only when the worker recycled at `--max-tasks-per-child=500`.
    #
    # Cost is one `ingest.get_pipeline` per file. A TTL would bound the staleness
    # instead of removing it; this is the pattern `reindex_task` already uses.
    from app.services.search.pipelines import reset_neural_pipeline_state

    reset_neural_pipeline_state()

    # Create a tracked Task record
    with session_scope() as db:
        create_task_record(db, task_id, user_id, file_id, "search_indexing")
        update_task_status(db, task_id, "in_progress", progress=0.1)

    total_start = time.time()
    benchmark_timing.mark(pipeline_task_id, "search_index_chunks_start")

    try:
        # Single DB session: fetch segments (with speaker joinedload),
        # media_file, tags/collections, and the access-list in one sweep.
        # Previously the task opened three separate sessions and issued
        # three segment-range queries for the same ``media_file_id``; that
        # doubled row-read pressure on Postgres for every completed file.
        # Phase 2 PR #10: consolidate to one session, one segment fetch.
        from app.services.opensearch_service import index_transcript
        from app.tasks.transcription.storage import generate_full_transcript
        from app.tasks.transcription.storage import get_unique_speaker_names

        with session_scope() as db:
            update_task_status(db, task_id, "in_progress", progress=0.2)

            media_file = get_refreshed_object(db, MediaFile, file_id)
            if not media_file:
                raise FileGoneError(f"Media file {file_id} not found")
            # Decided ONCE for the file: a decision per segment is a policy resolution per
            # segment. Unreadable = hidden (`voiceprints_allowed` fails closed).
            from app.services.privacy.gates import voiceprints_allowed

            voiceprint_names = voiceprints_allowed(file_id, db)
            transcript_saved_at = media_file.completed_at
            # Before the snapshot below: a rename or tag change landing while this index
            # runs is overwritten by its bulk write, so it is checked for afterwards.
            inputs_before = read_index_inputs(db, file_id, voiceprint_names=voiceprint_names)

            # start_time alone is NOT a total order: overlapping speech and
            # interpolated backchannels routinely share an onset (measured on the
            # eval corpus: 3,072 tie groups covering 6,152 segments). Postgres then
            # returns tied rows in physical order, which a delete-then-bulk-insert
            # reshuffles — so the same transcript re-indexed produced a DIFFERENT
            # speaker-turn grouping, a different chunk count, and a different
            # nDCG@10. Ordering by (start_time, end_time, id) makes the sequence a
            # function of the data alone, so re-indexing is reproducible.
            segments = (
                db.query(TranscriptSegment)
                .options(joinedload(TranscriptSegment.speaker))
                .filter(TranscriptSegment.media_file_id == file_id)
                .order_by(
                    TranscriptSegment.start_time,
                    TranscriptSegment.end_time,
                    TranscriptSegment.id,
                )
                .all()
            )

            if not segments:
                logger.warning(f"No segments found for file {file_uuid}, skipping indexing")
                update_task_status(db, task_id, "completed", progress=1.0, completed=True)
                return {"status": "skipped", "reason": "no_segments"}

            # Shared per-segment derived values consumed by both indexes.
            # Chunk-level index wants a non-null, CANONICAL fallback
            # (`resolve_chunk_speaker_name`) so the BM25 ``speaker`` field is
            # always filterable and agrees with every other plane on how "no
            # attribution" spells; the full-doc index wants the raw name or
            # None to preserve speaker-transition structure in the document
            # body.
            from app.utils.speaker_identity_source import visible_profile_id

            seg_dicts_full: list[dict[str, str | None]] = []
            segment_dicts: list[dict[str, float | str | int | None]] = []
            for seg in segments:
                speaker_obj = seg.speaker
                raw_name = speaker_obj.name if speaker_obj else None
                chunk_speaker = resolve_chunk_speaker_name(
                    speaker_obj, voiceprint_names=voiceprint_names
                )

                seg_dicts_full.append({"text": seg.text, "speaker": raw_name})
                segment_dicts.append(
                    {
                        "start": float(seg.start_time),
                        "end": float(seg.end_time),
                        "text": seg.text or "",
                        "speaker": chunk_speaker,
                        # The joinedload above already attached `speaker`, so
                        # these two are plain column reads — no new query. Both
                        # are None (and therefore absent from the chunk doc,
                        # see chunking_service._make_chunk) for an unresolved
                        # segment; downstream readers must use an `exists`
                        # compat arm rather than assume the field is present.
                        "speaker_id": speaker_obj.id if speaker_obj else None,
                        "profile_id": (
                            visible_profile_id(
                                speaker_obj.profile_id,
                                speaker_obj.identity_source,
                                voiceprint_names,
                            )
                            if speaker_obj
                            else None
                        ),
                    }
                )

            # Extract per-file metadata from the MediaFile while the session
            # is still open — relationship access (tags, collections)
            # requires attached ORM state.
            meta = FileIndexMetadata.from_media_file(db, media_file)
            # SORTED, not `list(set(...))` — see storage.get_unique_speaker_names
            # (issue #455). Python randomises string hashing per process unless
            # PYTHONHASHSEED is pinned (it is not, anywhere), so set iteration
            # order differed between workers. This list goes into every chunk
            # document, so an unsorted one made the same transcript index to
            # different content — and therefore different EMBEDDINGS — depending
            # on which worker happened to pick up the task.
            from app.utils.speaker_labels import UNKNOWN_SPEAKER_LABELS

            speaker_names = sorted(
                {
                    str(s["speaker"])
                    for s in segment_dicts
                    if s["speaker"] not in UNKNOWN_SPEAKER_LABELS
                }
            )
            update_task_status(db, task_id, "in_progress", progress=0.4)

        # Phase 2 PR #5: full-document transcript index runs here on the
        # embedding worker (moved off the CPU postprocess critical path).
        # Best-effort — a failure here must not block the chunk-level index.
        try:
            full_transcript = generate_full_transcript(seg_dicts_full)
            doc_speaker_names = get_unique_speaker_names(seg_dicts_full)
            index_transcript(
                file_id,
                file_uuid,
                user_id,
                full_transcript,
                doc_speaker_names,
                meta.title,
                organization_id=meta.organization_id,
                availability=meta.availability,
            )
        except OpenSearchException as full_doc_err:
            logger.warning(
                f"Full-document transcript indexing failed (non-fatal): {full_doc_err}",
                exc_info=True,
            )

        indexing_service = TranscriptIndexingService()
        result = indexing_service.index_transcript_chunks(
            file_id=file_id,
            file_uuid=file_uuid,
            user_id=user_id,
            segments=segment_dicts,
            speakers=speaker_names,
            **meta.chunk_fields(),
        )

        requeue_if_inputs_moved(
            file_id=file_id, file_uuid=file_uuid, user_id=user_id, before=inputs_before
        )

        total_ms = round((time.time() - total_start) * 1000)

        # `index_transcript_chunks` returns a dict or RAISES (issue #495). It used to
        # be able to return a bare int, and that arm is what turned every indexing
        # failure into a reported success: the method swallowed its exception and
        # returned 0, this branch wrapped it as `{"chunk_count": 0}`, and the task went
        # on to mark the row completed and return `"status": "success"`.
        #
        # The int was ALSO the legitimate "nothing to index" answer (no client, no
        # segments, no chunks generated), which is exactly why the failure was
        # invisible — the two were the same value. Those cases now return a dict
        # carrying a `reason`, and a genuine failure reaches the `except` below.
        timing = result

        # Mark task as completed
        with session_scope() as db:
            update_task_status(db, task_id, "completed", progress=1.0, completed=True)

        logger.info(
            f"Search indexing completed for file {file_uuid}: "
            f"{timing.get('chunk_count', 0)} chunks in {total_ms}ms"
        )
        benchmark_timing.mark(pipeline_task_id, "search_index_chunks_end")
        from app.services.search import index_retry

        index_retry.record_search_ready(transcript_saved_at)
        return {"status": "success", "file_id": file_id, **timing}

    except Exception as exc:
        logger.error(f"Search indexing failed for file {file_uuid}: {exc}")
        benchmark_timing.mark(pipeline_task_id, "search_index_chunks_end")

        from app.services.engine_roles.roles import EngineRole
        from app.services.engine_roles.unavailable import role_unavailable

        unavailable = role_unavailable(exc, EngineRole.TEXT_EMBED)
        if unavailable is not None:
            return _wait_for_embedder(self, task_id, file_id, unavailable, exc)

        from app.services.search import index_retry

        max_attempts = index_retry.max_retry_attempts()
        attempt = int(self.request.retries)
        will_retry = not isinstance(exc, FileGoneError) and attempt < max_attempts
        countdown = index_retry.retry_delay_seconds(attempt) if will_retry else 0

        # While another attempt is scheduled the row stays "pending" with the reason, so the
        # file shows indexing as outstanding rather than as a terminal failure. It is "failed"
        # only once the retry horizon is spent (the periodic sweep then re-dispatches it) or the
        # error cannot be retried.
        try:
            with session_scope() as db:
                if will_retry:
                    update_task_status(
                        db,
                        task_id,
                        "pending",
                        error_message=(
                            f"Search indexing will retry in {countdown}s "
                            f"(attempt {attempt + 1} failed): {exc}"
                        ),
                    )
                else:
                    update_task_status(db, task_id, "failed", error_message=str(exc))
        except SQLAlchemyError:
            logger.exception(f"Failed to update task status for {task_id}")

        # Record this attempt's wall-clock into per_retry_timings so the
        # analysis layer can tell retry-inflated wall-clock apart from
        # first-try wall-clock (Phase 2 PR #8, G26).
        benchmark_timing.record_retry(
            pipeline_task_id,
            stage="search_index",
            attempt=attempt + 1,
            start=total_start,
            end=time.time(),
            error=str(exc),
        )

        if will_retry:
            index_retry.record_failure("retrying")
            index_retry.record_retry()
            # Jump the queue: a retried run goes out ahead of first attempts.
            raise self.retry(
                exc=exc,
                countdown=countdown,
                max_retries=max_attempts,
                priority=EmbeddingPriority.PIPELINE_RETRY,
            ) from exc

        index_retry.record_failure("terminal" if isinstance(exc, FileGoneError) else "exhausted")
        return {"status": "failed", "file_id": file_id, "error": str(exc)}


def _wait_for_embedder(
    task: Any, task_id: str, file_id: int, unavailable: Any, exc: Exception
) -> dict[str, Any]:
    """The embedder cannot serve: retry on the engine-role policy, then park as waiting.

    Not the OpenSearch retry horizon above: that budget (hours) is for a cluster outage, and
    spending it against an engine whose model failed to load retried for six hours and then
    handed the file to the sweep, which started over. Here the retries are bounded by
    ``RetryPolicy`` (full jitter, ``Retry-After`` honoured) and the row then waits, visibly,
    until ``system.health_check`` sees ``text.embed`` ready and re-queues it.
    """
    from app.db.session_utils import session_scope
    from app.services.engine_roles.backoff import DEFAULT_POLICY
    from app.services.engine_roles.waiting import WaitingState
    from app.services.engine_roles.waiting import mark_waiting
    from app.services.engine_roles.waiting import waiting_message
    from app.services.jobs.task_status import update_task_status
    from app.services.search import index_retry

    attempt = int(task.request.retries)
    if DEFAULT_POLICY.can_retry(attempt):
        countdown = DEFAULT_POLICY.delay(attempt, unavailable.retry_after_s)
        state = WaitingState(unavailable.role, unavailable.reason)
        logger.warning(
            f"Search indexing for file {file_id} waits for {state.role.value} "
            f"({state.reason.value}); retry {attempt + 1}/{DEFAULT_POLICY.max_retries} "
            f"in {countdown}s"
        )
        try:
            with session_scope() as db:
                update_task_status(db, task_id, "pending", error_message=waiting_message(state))
        except SQLAlchemyError:
            logger.exception(f"Failed to update task status for {task_id}")
        index_retry.record_failure("retrying")
        index_retry.record_retry()
        raise task.retry(
            exc=exc,
            countdown=countdown,
            max_retries=DEFAULT_POLICY.max_retries,
            priority=EmbeddingPriority.PIPELINE_RETRY,
        ) from exc
    with session_scope() as db:
        state = mark_waiting(db, task_id, unavailable)
    index_retry.record_failure("waiting")
    return {"status": "waiting", "file_id": file_id, "waiting_for": state.role.value}


@celery_app.task(
    name="backfill_speaker_id_fields",
    base=OneShotTask,
    priority=UtilityPriority.ROUTINE,
)
def backfill_speaker_id_fields_task(limit: int = 200) -> dict[str, Any]:
    """OPT-IN maintenance pass: accelerate coverage of ``speaker_id``/``profile_id``.

    **Nothing dispatches this automatically.** The two fields are written going
    forward and backfilled LAZILY — rename propagation, a per-file reprocess, or
    the ordinary next time a file is reindexed for any other reason all pick them
    up for free (``chunking_service._make_chunk`` writes them whenever the segment
    dicts it is handed carry them, which both ``index_transcript_search_task`` and
    ``reindex_task._extract_file_metadata`` now do). This task exists only for an
    operator who wants to accelerate that ahead of natural churn; call it by hand
    or wire it to a schedule deliberately — it is not part of the indexing pipeline.

    It is a THIN wrapper around the existing, already-safe per-user
    ``reindex_transcripts_task`` coordinator, not a second bulk OpenSearch write
    path: it only decides WHICH (user, file) pairs are missing the fields, then
    reuses that coordinator's lock, orphan-sweep and progress-tracking machinery
    exactly as a manual "reindex this file" action would.

    Candidates are found with a ``composite`` aggregation over CHUNK-plane
    documents lacking ``speaker_id`` — paginated by ``after_key``, not the
    50,000-bucket ``terms`` ceiling ``_get_indexed_uuids`` has (see its warning in
    ``tasks/search_maintenance_task.py``), so this scales past that ceiling by
    construction rather than by coincidence of corpus size.

    Args:
        limit: Maximum number of distinct files to dispatch a reindex for in one
            call — a maintenance knob bounding queue impact, not a target to hit.

    Returns:
        Dict with ``status`` and, when files were found, ``dispatched_files`` /
        ``dispatched_users``.
    """
    from app.services.ingest_artifacts.index_mapping import chunk_plane_clause
    from app.services.opensearch_service import get_opensearch_client

    client = get_opensearch_client()
    if not client:
        return {"status": "skipped", "reason": "no_opensearch"}

    from app.core.config import settings as app_settings

    index_name = app_settings.OPENSEARCH_CHUNKS_INDEX
    try:
        if not client.indices.exists(index=index_name):
            return {"status": "skipped", "reason": "no_index"}
    except OpenSearchException as e:
        logger.error(f"speaker_id backfill: could not check index existence: {e}", exc_info=True)
        return {"status": "skipped", "reason": "opensearch_error"}

    by_user: dict[int, set[str]] = {}
    after_key: dict[str, Any] | None = None
    collected = 0
    survey_failed = False

    while collected < limit:
        page_size = min(100, limit - collected)
        composite: dict[str, Any] = {
            "size": page_size,
            "sources": [
                {"user_id": {"terms": {"field": "user_id"}}},
                {"file_uuid": {"terms": {"field": "file_uuid"}}},
            ],
        }
        if after_key:
            composite["after"] = after_key

        try:
            response = client.search(
                index=all_alias(),
                body={
                    "size": 0,
                    "query": {
                        "bool": {
                            "filter": [chunk_plane_clause()],
                            "must_not": [{"exists": {"field": "speaker_id"}}],
                        }
                    },
                    "aggs": {"files": {"composite": composite}},
                },
            )
        except OpenSearchException as e:
            logger.error(f"speaker_id backfill: candidate survey failed: {e}", exc_info=True)
            survey_failed = True
            break

        files_agg = (response.get("aggregations") or {}).get("files", {})
        buckets = files_agg.get("buckets", [])
        if not buckets:
            break

        for bucket in buckets:
            key = bucket.get("key", {})
            user_id, file_uuid = key.get("user_id"), key.get("file_uuid")
            if user_id is None or file_uuid is None:
                continue
            by_user.setdefault(int(user_id), set()).add(str(file_uuid))
            collected += 1

        after_key = files_agg.get("after_key")
        if not after_key:
            break

    if not by_user:
        if survey_failed:
            # An unreachable index is not "fully covered".
            return {"status": "skipped", "reason": "opensearch_error"}
        return {"status": "skipped", "reason": "fully_covered"}

    from app.core.queues import CPUPriority
    from app.tasks.search.reindex_task import reindex_transcripts_task

    dispatched_files = 0
    for user_id, file_uuids in by_user.items():
        reindex_transcripts_task.apply_async(
            args=[user_id, sorted(file_uuids)],
            priority=CPUPriority.MAINTENANCE,
        )
        dispatched_files += len(file_uuids)

    logger.info(
        f"speaker_id backfill: dispatched reindex for {dispatched_files} file(s) "
        f"across {len(by_user)} user(s)"
    )
    return {
        "status": "dispatched",
        "dispatched_files": dispatched_files,
        "dispatched_users": len(by_user),
        "survey_complete": not survey_failed,
    }
