"""Periodic search index maintenance task.

Detects unindexed files and dispatches reindex tasks to ensure
all completed transcripts are searchable.
"""

import contextlib
import logging
from typing import Any

from kombu.exceptions import OperationalError as BrokerUnavailableError
from opensearchpy.exceptions import OpenSearchException

from app.core.celery import celery_app
from app.core.constants.search import NEURAL_BOOTSTRAP_LOCK_KEY
from app.core.constants.search import NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS
from app.core.queues import CPUPriority
from app.core.queues import NLPPriority
from app.core.queues import UtilityPriority
from app.core.redis import get_redis
from app.core.task_policy import OneShotTask
from app.services.ingest_artifacts.index_mapping import chunk_plane_clause
from app.services.search.chunk_index_topology import all_alias
from app.utils.task_lock import with_task_lock

logger = logging.getLogger(__name__)

#: Cap on how many files get a ``file_facts`` backfill dispatch per maintenance tick.
#: Bounded so a large backlog (every file completed before v390 shipped) drains over
#: several 6-hourly runs instead of flooding the nlp queue in one shot; unbounded
#: dispatch is also how a beat tick becomes an outage, the same reasoning
#: `_report_embedding_provenance` already documents for not auto-reindexing.
FACTS_BACKFILL_BATCH_SIZE = 200


#: Files per page of the "which files have chunks" survey (one composite-aggregation page).
INDEXED_UUIDS_PAGE_SIZE = 10_000


def _get_indexed_uuids(page_size: int = INDEXED_UUIDS_PAGE_SIZE) -> set[str] | None:
    """Query OpenSearch to get all file UUIDs currently in the chunks index.

    Reads through the all alias, which a 0.6.x chunk index is not in until something adds it:
    probing the alias without adding it first read an upgraded library as "nothing indexed" and
    queued a reindex of every file at the first start (pre-release review F6). The alias add is
    the cheap, idempotent one ``ensure_chunks_index_exists`` does; no index is created here.

    Pages with a composite aggregation, the documented way to read every bucket
    (https://docs.opensearch.org/latest/aggregations/bucket/composite/): a ``terms`` aggregation
    stops at its ``size``, and every file past it read as unindexed on every pass.

    Args:
        page_size: Files per page.

    Returns:
        Set of file UUID strings already indexed, or None if OpenSearch
        is unreachable / query failed (callers must handle None to avoid
        treating a query failure as "nothing is indexed").
    """
    from app.services.opensearch_service import opensearch_client
    from app.services.search.index_admin import ensure_all_alias

    if not opensearch_client:
        return None

    index_name = all_alias()
    try:
        if not ensure_all_alias(opensearch_client):
            return set()

        with contextlib.suppress(Exception):
            opensearch_client.indices.refresh(index=index_name)

        found: set[str] = set()
        after: dict[str, Any] | None = None
        while True:
            composite: dict[str, Any] = {
                "size": page_size,
                "sources": [{"file_uuid": {"terms": {"field": "file_uuid"}}}],
            }
            if after is not None:
                composite["after"] = after
            response = opensearch_client.search(
                index=index_name,
                body={
                    "size": 0,
                    # Addendum G4: "is this file indexed?" must mean "does it have
                    # CHUNKS?". Counting any document per file_uuid makes a
                    # digest-only file — what a partially failed rebuild leaves —
                    # look indexed, so auto-repair never fires for it.
                    "query": {"bool": {"filter": [chunk_plane_clause()]}},
                    "aggs": {"file_uuids": {"composite": composite}},
                },
            )
            agg = response.get("aggregations", {}).get("file_uuids", {})
            buckets = agg.get("buckets", [])
            found.update(b["key"]["file_uuid"] for b in buckets)
            after = agg.get("after_key")
            if not buckets or after is None:
                return found
    except OpenSearchException as e:
        logger.warning(f"Could not check indexed files: {e}", exc_info=True)
        return None


def _report_embedding_provenance(stats: dict[str, int | bool | str]) -> None:
    """Log when the index holds vectors from more than one embedding model (#437).

    This is the only **automatic** detector of a mixed vector space, and it is
    here because this task is the only thing that periodically asks whether the
    index is what it should be. It cannot be the ordinary write path:
    ``ensure_chunks_index_exists`` runs on every single indexing call.

    It deliberately does not act. Reindexing is the cure, but the cure is a full
    re-embed of every user's corpus, and dispatching that from a beat tick on the
    strength of one aggregation is how a health check becomes an outage. The
    remedy is a tenant move (``PUT /search/personal-model``) or a rebuild
    (``POST /search/rebuild``), which an operator chooses to run.

    Args:
        stats: The maintenance stats dict, annotated in place.
    """
    from app.services.search.embedding_provenance import survey_embedding_models

    survey = survey_embedding_models()
    stats["embedding_provenance"] = survey.verdict
    if survey.mixed:
        logger.error(survey.describe())
    elif survey.verdict == "partially_unattributed":
        logger.info(survey.describe())


def _report_neural_bootstrap_state(stats: dict[str, int | bool | str]) -> None:
    """Annotate the 6-hourly maintenance log with the neural bootstrap's health (#625).

    This task and the dedicated ``neural_search_bootstrap`` beat task (every 10 minutes) are
    independent — this call is a cheap probe added to an existing log line, not a second
    self-heal mechanism.

    Args:
        stats: The maintenance stats dict, annotated in place.
    """
    from app.services.search.neural_bootstrap import neural_search_ready

    stats["neural_bootstrap"] = "ok" if neural_search_ready() else "degraded"


def _find_unindexed_by_user(
    completed_files: list[Any], indexed_uuids: set[str]
) -> dict[int, list[str]]:
    """Group unindexed files by user ID.

    Args:
        completed_files: List of MediaFile ORM objects with status COMPLETED.
        indexed_uuids: Set of file UUIDs already in the search index.

    Returns:
        Dict mapping user_id to list of unindexed file UUID strings.
    """
    unindexed_by_user: dict[int, list[str]] = {}
    for f in completed_files:
        file_uuid = str(f.uuid)
        if file_uuid not in indexed_uuids:
            user_id = int(f.user_id)
            if user_id not in unindexed_by_user:
                unindexed_by_user[user_id] = []
            unindexed_by_user[user_id].append(file_uuid)
    return unindexed_by_user


def _dispatch_reindex_tasks(unindexed_by_user: dict[int, list[str]]) -> int:
    """Dispatch reindex Celery tasks for each user with unindexed files.

    Args:
        unindexed_by_user: Dict mapping user_id to list of file UUIDs.

    Returns:
        The number of users whose reindex task could not be published.
    """
    from app.tasks.search.reindex_task import reindex_transcripts_task

    failed_users = 0
    for user_id, file_uuids in unindexed_by_user.items():
        try:
            reindex_transcripts_task.delay(
                user_id=user_id,
                file_uuids=file_uuids,
            )
            logger.info(f"Dispatched reindex for user {user_id}: {len(file_uuids)} files")
        except BrokerUnavailableError as e:
            failed_users += 1
            logger.error(f"Failed to dispatch reindex for user {user_id}: {e}", exc_info=True)
    return failed_users


#: Lock key for this task. Matches the registered Celery task name, the same
#: convention ``recovery.periodic_health_check_task`` follows.
MAINTENANCE_LOCK_KEY = "search_index_maintenance"


@celery_app.task(
    name="search_index_maintenance", base=OneShotTask, priority=CPUPriority.MAINTENANCE
)
@with_task_lock(MAINTENANCE_LOCK_KEY, timeout=3600)
def search_index_maintenance_task() -> dict[str, Any]:
    """Check for completed files missing from the search index and trigger re-indexing.

    This task runs periodically via Celery Beat and on startup to ensure
    all completed transcripts are searchable. This handles:
    - First-time setup: existing files before search feature was added
    - Failed indexing: files where chunk indexing failed during transcription
    - Index recovery: after OpenSearch data loss or index recreation

    Concurrency is held off by ``with_task_lock`` rather than a hand-rolled
    ``SET NX``. The lock is a renewed lease, so a pass that runs long keeps it
    (the old fixed 120 s TTL let a second pass start under a slow first one),
    and with Redis down this task is skipped rather than run unlocked.

    Returns:
        Dict with maintenance stats, or ``with_task_lock``'s ``{"skipped": True,
        ...}`` when another pass already holds the lock.
    """
    return _run_search_maintenance()


#: Lock key for the index self-heal that request and task paths request instead of repairing
#: inline (``opensearch_service.repair.request_index_selfheal``).
INDEX_SELFHEAL_LOCK_KEY = "opensearch_index_selfheal"


@celery_app.task(
    name="search_index_selfheal", base=OneShotTask, priority=UtilityPriority.OPERATIONAL
)
@with_task_lock(INDEX_SELFHEAL_LOCK_KEY, timeout=900)
def search_index_selfheal_task() -> list[str]:
    """Probe the speaker, legacy and chunk indices and repair only what the probe finds damaged.

    The same two checks the startup and periodic health check run (issue #540), behind their own
    lock so a burst of requests produces one pass.

    Returns:
        Names of the indices repaired, or ``with_task_lock``'s skipped dict via the decorator.
    """
    from app.services.opensearch_service import check_and_repair_indices
    from app.services.search.index_health import check_and_repair_chunks_index

    return check_and_repair_indices() + check_and_repair_chunks_index()


# The neural-search bootstrap self-heal (issue #625) takes NEURAL_BOOTSTRAP_LOCK_KEY. The
# recovery arm can block up to ~420s inside ``_deploy_registered``, so the lock timeout must
# exceed that worst case by a wide margin: see NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS in
# constants.py.
@celery_app.task(name="neural_search_bootstrap", base=OneShotTask, priority=UtilityPriority.ROUTINE)
@with_task_lock(NEURAL_BOOTSTRAP_LOCK_KEY, timeout=NEURAL_BOOTSTRAP_LOCK_TIMEOUT_SECONDS)
def neural_search_bootstrap_task() -> dict[str, Any]:
    """Self-heal neural search every 10 minutes (issue #625).

    Runs the same idempotent ``neural_bootstrap.ensure_neural_search_bootstrap`` the startup
    fast path in ``app.startup.warmups`` runs once. A healthy deployment pays only the cheap probe on
    every tick; a degraded one retries with exponential backoff (capped at
    ``NEURAL_BOOTSTRAP_MAX_BACKOFF_SECONDS``) and never gives up — see
    ``backend/app/services/search/CLAUDE.md``'s "The bootstrap self-heals" section for why
    this exists as a beat task rather than a longer startup ceiling.

    Returns:
        Dict from ``neural_bootstrap.run_bootstrap_tick``, or ``with_task_lock``'s
        ``{"skipped": True, ...}`` when another tick already holds the lock.
    """
    from app.services.search.neural_bootstrap import run_bootstrap_tick

    return run_bootstrap_tick()


def _dispatch_facts_backfill(
    db: Any, stats: dict[str, int | bool | str], *, batch_size: int = FACTS_BACKFILL_BATCH_SIZE
) -> None:
    """Dispatch artifact generation for completed files with no ``file_facts`` row.

    Files that finished transcription before ``file_facts`` (v390, #383 Phase 2) existed
    permanently lack it: nothing else ever revisits a COMPLETED file, so without this arm
    the coverage map's INNER JOIN (now an outer join, see
    ``services/chat/mapreduce.scope_digest_hits``) would keep dropping them on every
    upgraded deployment forever, and a later "we covered every file in scope" guarantee
    would be false on any library that predates this table.

    Covers **all users** — this is server-side maintenance over the whole installation,
    not a per-owner operation like the reindex arm above. Ordered newest-first
    (``MediaFile.id`` descending, ids are time-ordered UUIDv7-adjacent auto-increment) so
    a large backlog backfills the most recently completed — and most likely to be
    actively viewed — files first.

    Args:
        db: Open session (short-lived; this function only reads and dispatches).
        stats: The maintenance stats dict, annotated in place with
            ``missing_facts_files`` (files found missing a row, before the batch cap) and
            ``facts_backfill_dispatched`` (how many were actually dispatched this tick).
        batch_size: Cap on dispatches this tick. Parameterized so tests can exercise the
            cap without monkeypatching the module constant.
    """
    from app.services.search.search_task_queries import count_files_missing_facts
    from app.services.search.search_task_queries import files_missing_facts
    from app.tasks.ingest_artifacts.ingest_artifacts_task import dispatch_file_facts

    stats["missing_facts_files"] = count_files_missing_facts(db)
    stats["facts_backfill_dispatched"] = 0
    if not stats["missing_facts_files"]:
        return

    file_ids = files_missing_facts(db, batch_size)

    for file_id in file_ids:
        # dispatch_file_facts already contains its own try/except — a broker hiccup on
        # one file must not stop the rest of the batch from being dispatched.
        # BACKGROUND priority: the whole batch is queued at once, and with Redis priorities
        # (priority_steps 0-9, queue_order_strategy=priority, prefetch 1) a file a user just
        # transcribed (AUTO_PIPELINE) is still taken first. A Celery rate_limit would not
        # bound the burst: it is per worker instance, not global (Celery task docs).
        dispatch_file_facts(file_id, priority=NLPPriority.BACKGROUND)
    stats["facts_backfill_dispatched"] = len(file_ids)
    logger.info(
        "file_facts backfill: dispatched artifact generation for %d completed file(s) "
        "with no file_facts row (batch capped at %d)",
        len(file_ids),
        batch_size,
    )


def _run_label_resync_arm(db: Any, stats: dict[str, int | bool | str]) -> None:
    """Finish a pending voiceprint-switch relabelling and look for labels that drifted.

    ``privacy.label_resync`` normally does the first part right after the switch changes; this
    covers a dispatch that never ran (broker down, worker lost) and a scope that stayed
    pending because some files could not be queued. The drift scan catches what no switch hook
    can see: a derived deployment's ceiling resolver or consent hook changing its answer.
    Each part is contained: a failure here must not stop the rest of the maintenance pass.

    Args:
        db: Open session.
        stats: The maintenance stats dict, annotated in place.
    """
    from app.services.privacy.label_reindex import detect_label_drift
    from app.services.privacy.label_reindex import read_pending
    from app.services.privacy.label_reindex import run_label_resync

    stats["label_resync_scopes"] = 0
    stats["label_drift_files"] = 0
    try:
        if read_pending(db):
            outcomes = run_label_resync(db)
            stats["label_resync_scopes"] = sum(1 for o in outcomes if o.finished)
    except Exception:
        logger.exception("privacy label resync arm failed")
    try:
        stats["label_drift_files"] = detect_label_drift(db).drifted
    except Exception:
        logger.exception("privacy label drift scan failed")


def _is_reindex_running() -> bool:
    """Check if a reindex is already in progress (any user)."""
    r = get_redis()
    for _key in r.scan_iter(match="reindex_lock:*"):
        return True
    return False


def _run_search_maintenance() -> dict[str, Any]:
    """Inner implementation of search index maintenance.

    Guards against redundant work:
    - Skips dispatch if a reindex is already running for any user.
    """
    from app.db.session_utils import session_scope
    from app.services.search.search_task_queries import completed_files_with_segments

    stats: dict[str, int | bool | str] = {
        "total_completed_files": 0,
        "indexed_files": 0,
        "unindexed_files": 0,
        "reindex_triggered": False,
        "missing_facts_files": 0,
        "facts_backfill_dispatched": 0,
    }

    try:
        # file_facts backfill runs independent of the reindex-in-progress guard below:
        # it dispatches to the nlp queue, never cpu, so it cannot collide with a chunk
        # reindex, and skipping it whenever a reindex happens to be in flight would mean
        # an upgraded library only gets backfilled on a lucky tick.
        with session_scope() as db:
            _dispatch_facts_backfill(db, stats)

        # One-time correction of labels indexed from an LLM suggestion (owner decision
        # 2026-10-12). Independent of the guard below: it queues the debounced per-file
        # reindex, not a per-user coordinator.
        with session_scope() as db:
            from app.services.speakers.speaker_label_backfill import backfill_llm_suggested_labels

            backfill_llm_suggested_labels(db, stats)

        # A voiceprint switch changed and its relabelling is not finished, or the index holds
        # labels the policy no longer implies. Independent of the guard below for the same
        # reason: it queues the debounced per-file reindex, not a per-user coordinator.
        with session_scope() as db:
            _run_label_resync_arm(db, stats)

        # Don't dispatch reindex if one is already running
        if _is_reindex_running():
            logger.info("Reindex already in progress, skipping maintenance dispatch")
            stats["reindex_triggered"] = False
            return stats

        with session_scope() as db:
            # Only consider completed files that have transcript segments
            completed_files = completed_files_with_segments(db)

            if not completed_files:
                logger.info("No completed files found, nothing to maintain")
                return stats

            stats["total_completed_files"] = len(completed_files)

            indexed_uuids = _get_indexed_uuids()
            if indexed_uuids is None:
                logger.error("Cannot query OpenSearch — skipping search maintenance")
                stats["error"] = "opensearch_query_failed"
                return stats
            stats["indexed_files"] = len(indexed_uuids)
            _report_embedding_provenance(stats)
            _report_neural_bootstrap_state(stats)

            unindexed_by_user = _find_unindexed_by_user(completed_files, indexed_uuids)
            total_unindexed = sum(len(uuids) for uuids in unindexed_by_user.values())
            stats["unindexed_files"] = total_unindexed

            if total_unindexed == 0:
                logger.info(f"All {stats['total_completed_files']} completed files are indexed")
                return stats

            logger.info(
                f"Found {total_unindexed} unindexed files across "
                f"{len(unindexed_by_user)} users. Dispatching reindex tasks."
            )

            stats["reindex_dispatch_failures"] = _dispatch_reindex_tasks(unindexed_by_user)
            stats["reindex_triggered"] = True

    except Exception as e:
        logger.exception("Search maintenance task failed")
        stats["error"] = str(e)

    return stats
