"""Enhanced file management endpoints for error handling and recovery."""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.files import bulk_actions
from app.api.endpoints.files.crud import delete_media_file
from app.api.endpoints.files.crud import get_media_file_by_id
from app.api.endpoints.files.crud import get_media_file_by_uuid
from app.api.hold_refusal import refuse_reprocess_if_held
from app.core.enums import FileStatus
from app.core.exceptions import DomainError
from app.db.base import get_db
from app.legal.processing_gate import require_processing_allowed_for_file
from app.models.media import MediaFile
from app.models.user import User
from app.schemas.file_management import FileForceDeleteResponse
from app.schemas.file_management import FileRecoveryResponse
from app.schemas.file_management import StuckFilesRecoveryResponse
from app.schemas.file_management import StuckFilesResponse
from app.schemas.media import CancelFileResponse
from app.services.access.request_context import RequestContext
from app.services.jobs.stuck_file_listing import list_stuck_files
from app.services.jobs.stuck_file_recovery import check_for_stuck_files
from app.services.jobs.stuck_file_recovery import recover_stuck_file
from app.services.jobs.task_cancel import cancel_active_task
from app.services.jobs.task_endpoint_queries import file_uuids_by_id

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post("/{file_uuid}/cancel", response_model=CancelFileResponse)
def cancel_file_processing(
    file_uuid: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> CancelFileResponse:
    """Cancel active processing for a file."""
    try:
        db_file = get_media_file_by_uuid(
            db,
            file_uuid,
            current_user.id,
            bypass=ctx.bypass,
            organization_id=ctx.org_id,
            min_permission="editor",
        )
        file_id = db_file.id  # Get internal ID for task operations

        if db_file.status != FileStatus.PROCESSING:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File is not currently processing",
            )

        if not db_file.active_task_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No active task found for this file",
            )

        success = cancel_active_task(db, file_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to cancel file processing",
            )

        return CancelFileResponse(
            message="File processing cancelled successfully", file_id=str(db_file.uuid)
        )

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception(f"Error cancelling file {file_uuid}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error cancelling file processing",
        ) from e


@router.post(
    "/{file_uuid}/recover",
    response_model=FileRecoveryResponse,
    summary="Recover a stuck file",
    responses={
        401: {"description": "No valid token."},
        403: {"description": "The caller may not edit the file, or a legal hold freezes it."},
        404: {"description": "No such file, or it belongs to another account."},
    },
)
def recover_file(
    file_uuid: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Attempt to recover a stuck file."""
    try:
        db_file = get_media_file_by_uuid(
            db,
            file_uuid,
            current_user.id,
            bypass=ctx.bypass,
            organization_id=ctx.org_id,
            min_permission="editor",
        )
        file_id = db_file.id  # Get internal ID for task operations
        require_processing_allowed_for_file(db, db_file)
        refuse_reprocess_if_held(db, int(file_id), actor=current_user, action="recover")

        success = recover_stuck_file(db, file_id)
        if not success:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to recover file",
            )

        # Refresh file to get updated status
        db.refresh(db_file)

        return {
            "message": "File recovery completed",
            "file_id": str(db_file.uuid),  # Use UUID for frontend
            "new_status": db_file.status,
            "recovery_attempts": db_file.recovery_attempts,
        }

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception(f"Error recovering file {file_uuid}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error recovering file",
        ) from e


@router.delete(
    "/{file_uuid}/force",
    response_model=FileForceDeleteResponse,
    summary="Move a file to the trash while a task runs (admin only)",
    responses={
        401: {"description": "No valid token."},
        403: {"description": "The caller is not an administrator."},
        404: {"description": "No such file, or it is outside the caller's tenant."},
    },
)
def force_delete_file(
    file_uuid: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Move a file to the trash even while a task is running on it (admin only).

    Since issue #1101 every delete is reversible, so this is the same move to the trash as
    ``DELETE /files/{uuid}`` (whose in-flight refusal is gone too); it no longer destroys
    anything. ``DELETE /files/{uuid}/purge`` is the explicit destroy, from the trash only.
    """
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can force delete files",
        )

    try:
        delete_media_file(
            db,
            file_uuid,
            current_user,
            organization_id=ctx.org_id,
            bypass=ctx.bypass,
            request=request,
        )
        return {"message": "File moved to the trash", "file_uuid": file_uuid}

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception(f"Error force deleting file {file_uuid}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error force deleting file",
        ) from e


@router.get(
    "/management/stuck",
    response_model=StuckFilesResponse,
    summary="List files stuck in processing",
    responses={
        401: {"description": "No valid token."},
        422: {"description": "A malformed `limit`, `threshold_hours` or `cursor`."},
    },
)
def get_stuck_files(
    threshold_hours: float = Query(
        2.0, gt=0, le=8760, description="Hours threshold for stuck detection"
    ),
    limit: int = Query(50, ge=1, le=100, description="Files per page"),
    cursor: str | None = Query(
        None, max_length=512, description="`next_cursor` of the previous page"
    ),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> StuckFilesResponse:
    """List files that appear stuck in processing, one page at a time.

    A caller sees only the files they may read in the active tenant; an administrator with
    platform reach sees every file in scope. Another account's file is never listed. Pass the
    returned `next_cursor` as `cursor` until it is null.
    """

    def readable_file(file_id: int) -> MediaFile | None:
        try:
            return get_media_file_by_id(
                db, file_id, ctx.user.id, bypass=ctx.bypass, organization_id=ctx.org_id
            )
        except (HTTPException, DomainError):
            return None

    page, next_cursor = list_stuck_files(
        db,
        readable_file=readable_file,
        threshold_hours=threshold_hours,
        limit=limit,
        cursor=cursor,
    )
    return StuckFilesResponse(
        stuck_files=page,
        total_count=len(page),
        threshold_hours=threshold_hours,
        next_cursor=next_cursor,
    )


# Included here, not at the top: route-matching order is registration order and the bulk
# action has always sat between the stuck listing and the orphan sweep.
router.include_router(bulk_actions.router)


@router.post(
    "/management/cleanup-orphaned",
    summary="Recover stuck files in bulk (admin only)",
    response_model=StuckFilesRecoveryResponse,
    responses={
        401: {"description": "No valid token."},
        403: {"description": "The caller is not an administrator."},
    },
)
def recover_stuck_files_bulk(
    dry_run: bool = Query(False, description="Preview changes without applying them"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Recover every file stuck mid-processing, deployment-wide (admin only).

    **The path is a misnomer and the behaviour is the contract.** This runs
    ``check_for_stuck_files`` (6 h threshold) and then ``recover_stuck_file`` over
    the result — it is the bulk sibling of ``POST /tasks/system/fix-file/{uuid}``
    and it has never touched an orphan. Real orphan cleanup (rows whose storage
    object is gone, and the reverse) is ``POST /admin/data-integrity``. The path
    stays as it is because operator runbooks and cron jobs already call it;
    renaming it would break them to fix a spelling.

    The response used to carry a ``marked_orphaned`` counter that was initialized
    and never incremented, so it reported ``0`` on every call in every deployment
    — an operator reading it concluded there was nothing to clean up. It is gone
    rather than wired up: nothing in this handler marks anything orphaned.

    Args:
        dry_run: Count the stuck files and change nothing.
        current_user: The authenticated user.
        db: Database session.

    Returns:
        ``stuck_files_found``, how many were ``recovered``, per-file ``errors``,
        and the ``dry_run`` flag that was applied. A dry run always reports
        ``recovered: 0``.

    Raises:
        HTTPException: 403 for a non-admin caller, 500 if the sweep itself fails.
    """
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can recover stuck files",
        )

    try:
        # Find stuck files
        stuck_file_ids = check_for_stuck_files(db, stuck_threshold_hours=6)

        cleanup_results: dict[str, int | list[str] | bool] = {
            "stuck_files_found": len(stuck_file_ids),
            "recovered": 0,
            "errors": [],
            "dry_run": dry_run,
        }

        if not dry_run:
            # The messages name a file by its uuid; the integer key stays on the server.
            uuids = file_uuids_by_id(db, stuck_file_ids)
            for file_id in stuck_file_ids:
                try:
                    success = recover_stuck_file(db, file_id)
                    if success:
                        recovered_count = cleanup_results["recovered"]
                        assert isinstance(recovered_count, int)
                        cleanup_results["recovered"] = recovered_count + 1
                    else:
                        errors_list = cleanup_results["errors"]
                        if isinstance(errors_list, list):
                            errors_list.append(f"Failed to recover file {uuids.get(file_id)}")
                except Exception:
                    # Per-file failure is recorded and the sweep continues; the
                    # caller reads cleanup_results["errors"].
                    logger.exception(f"Stuck-file recovery failed for file {file_id}")
                    errors_list = cleanup_results["errors"]
                    if isinstance(errors_list, list):
                        # The exception text goes to the log only (no raw failure text on the
                        # wire, #786).
                        errors_list.append(f"Error processing file {uuids.get(file_id)}")

        return cleanup_results

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.exception(f"Error in bulk stuck-file recovery: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error recovering stuck files",
        ) from e
