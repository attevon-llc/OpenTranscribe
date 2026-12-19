"""API endpoints for speaker embedding migration status (v3 to v4).

Status, progress, stop, finalize and mode. Extraction itself is not started here: the v5
voiceprint upgrade re-embeds through ``ot-engine`` (``/admin/voiceprint-upgrade``).
"""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.endpoints.auth import get_current_active_superuser
from app.core.db_overload import reraise_db_overload
from app.core.exceptions import DomainError
from app.db.base import get_db
from app.db.session_utils import end_read_transaction
from app.models.user import User
from app.services.embeddings.embedding_mode_service import EmbeddingModeService
from app.services.embeddings.migration_file_queries import completed_file_count
from app.services.embeddings.migration_file_queries import completed_file_ids
from app.services.embeddings.migration_lock_service import migration_lock
from app.services.embeddings.migration_progress_service import migration_progress
from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS
from app.services.privacy.migration_scope import summarize_migration_scopes

router = APIRouter()
logger = logging.getLogger(__name__)


def _compute_ground_truth_status(db: Session) -> dict | None:
    """Compute true migration state from OpenSearch + DB when Redis data is stale.

    Only counts files that have embeddable speakers (>= 0.5s segments).
    Files with no speakers or only sub-0.5s segments are excluded — they
    legitimately cannot produce embeddings and are not "stalled".

    Returns dict with stalled info or None if not stalled. Raises when the database or
    OpenSearch cannot be read: "not stalled" is a verdict, an outage is not one.
    """
    from app.tasks.embeddings.embedding_migration_v4_scope import (
        _count_embeddable_speakers_per_file,
    )
    from app.tasks.embeddings.embedding_migration_v4_scope import _get_already_migrated_file_ids

    completed_ids = completed_file_ids(db)

    if not completed_ids:
        return None

    # Only count files that actually have embeddable speakers
    embeddable_counts = _count_embeddable_speakers_per_file(completed_ids, db)
    # The OpenSearch aggregation behind the next call holds no Postgres transaction.
    end_read_transaction(db)
    migratable_ids = {fid for fid, count in embeddable_counts.items() if count > 0}

    if not migratable_ids:
        return None

    already_migrated_ids = _get_already_migrated_file_ids(db)
    migrated_count = len(migratable_ids & already_migrated_ids)

    remaining = len(migratable_ids) - migrated_count
    if remaining <= 0:
        return None

    return {
        "stalled": True,
        "total_completed_files": len(migratable_ids),
        "migrated_files": migrated_count,
        "remaining_files": remaining,
    }


@router.get("/status")
def get_migration_status(
    current_user: User = Depends(get_current_active_superuser),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Get the current speaker embedding migration status.

    Returns information about:
    - Current embedding mode (v3 or v4)
    - Whether migration is needed
    - Document counts in each index
    - Progress tracking (if migration is running)
    - Stalled migration detection (when Redis data expired)
    - ``policy_skipped``: how many files and scopes a migration would skip because their
      voiceprint switch is off, so the admin is warned before starting

    Degrades gracefully when OpenSearch is unavailable: still 200, with
    ``{"status": "error", "message": "OpenSearch not available"}`` in place of
    the index fields; ``mode_info``/``progress``/``stalled`` are always present
    (mode defaults to v4, progress to the not-running envelope).
    """
    from app.tasks.embeddings.embedding_migration_v4_scope import (
        get_migration_status as read_status,
    )

    try:
        status = read_status()

        # Add mode info
        status["mode_info"] = EmbeddingModeService.get_mode_info()

        # Add progress tracking info from Redis
        progress = migration_progress.get_status()
        status["progress"] = progress

        # Issue #657, defect 4: this was hardcoded False even after the lock
        # was actually wired up - now reports the real lock state.
        status["transcription_paused"] = migration_lock.is_active()

        # Issue #657, defect 6: the UI ETA used to multiply v3_document_count
        # (speaker DOCUMENTS) by a per-file constant, as if they were files -
        # overcounting by however many speakers the average file has.
        # completed_file_count is the actual unit the ETA formula needs.
        status["completed_file_count"] = completed_file_count(db)

        # Privacy policy (#1280, plan Q3): the scopes this run will skip, shown BEFORE it starts.
        status["policy_skipped"] = summarize_migration_scopes(db).to_dict()

        # Detect stalled migration: v4 index has docs but mode is still v3
        # and Redis progress is empty/expired (no running migration)
        status["stalled"] = False
        if (
            not progress.get("running")
            and status.get("current_mode") == "v3"
            and status.get("v4_document_count", 0) > 0
        ):
            try:
                ground_truth = _compute_ground_truth_status(db)
            except (SQLAlchemyError, *CLUSTER_UNAVAILABLE_ERRORS) as exc:
                # An overload is the request's 503; any other outage is reported rather
                # than answered as "not stalled".
                reraise_db_overload(exc)
                logger.warning("Could not compute ground truth status: %s", exc, exc_info=True)
                status["stalled_check_failed"] = True
            else:
                if ground_truth:
                    status["stalled"] = True
                    status["stalled_info"] = ground_truth

        return status

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error getting migration status: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e
