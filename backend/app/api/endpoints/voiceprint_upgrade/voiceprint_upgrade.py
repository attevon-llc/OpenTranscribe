"""The voiceprint upgrade: the admin run page (``/admin/voiceprint-upgrade``) and the banner.

Thin handlers over ``services/voiceprint_upgrade/control`` (plan §5.2): progress, rate, ETA and
the banner's audience are computed there and in ``voiceprint_upgrade_wire``. Admins read the
run; only a super_admin operates it (pause, resume, stop, throttle, export), and each operation
writes one ``admin.voiceprint_upgrade.control`` audit event whose details name the action only.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_superuser
from app.api.endpoints.auth import get_current_admin_user
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.endpoints.voiceprint_upgrade.voiceprint_upgrade_wire import ThrottleRequest
from app.api.endpoints.voiceprint_upgrade.voiceprint_upgrade_wire import VoiceprintUpgradeBanner
from app.api.endpoints.voiceprint_upgrade.voiceprint_upgrade_wire import VoiceprintUpgradeStatus
from app.api.response_docs import body_response
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.core.role_names import ROLE_SUPER_ADMIN
from app.db.base import get_db
from app.models.user import User
from app.services.access.request_context import RequestContext
from app.services.voiceprint_upgrade import control
from app.services.voiceprint_upgrade import csv_export
from app.services.voiceprint_upgrade.review_queue import Viewer
from app.services.voiceprint_upgrade.vocab import CsvKind
from app.utils.content_disposition import attachment_header

admin_router = APIRouter()
router = APIRouter()


def _audit(request: Request, user: User, details: dict[str, object]) -> None:
    client_ip, user_agent = _get_client_info(request)
    audit_logger.log_admin_action(
        event_type=AuditEventType.ADMIN_VOICEPRINT_UPGRADE_CONTROL,
        admin_user_id=int(user.id),
        admin_username=str(user.email),
        source_ip=client_ip,
        user_agent=user_agent,
        details=details,
    )


def _status(run_status: control.RunStatus, user: User) -> VoiceprintUpgradeStatus:
    return VoiceprintUpgradeStatus.build(run_status, can_operate=user.role == ROLE_SUPER_ADMIN)


@admin_router.get("", response_model=VoiceprintUpgradeStatus)
def get_upgrade_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> VoiceprintUpgradeStatus:
    """The run's state, per-phase progress, rate and ETA (admins read, super_admins operate)."""
    return _status(control.status(db), current_user)


@admin_router.post("/pause", response_model=VoiceprintUpgradeStatus)
def pause_upgrade(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_superuser),
) -> VoiceprintUpgradeStatus:
    """Finish the file in flight, then schedule nothing more. Idempotent."""
    result = control.pause(db, user_id=int(current_user.id))
    _audit(request, current_user, {"action": "pause"})
    return _status(result, current_user)


@admin_router.post("/resume", response_model=VoiceprintUpgradeStatus)
def resume_upgrade(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_superuser),
) -> VoiceprintUpgradeStatus:
    """Continue from the cursor. Idempotent (a duplicate step stands down on the run's lease)."""
    result = control.resume(db, user_id=int(current_user.id))
    _audit(request, current_user, {"action": "resume"})
    return _status(result, current_user)


@admin_router.post("/stop", response_model=VoiceprintUpgradeStatus)
def stop_upgrade(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_superuser),
) -> VoiceprintUpgradeStatus:
    """Stop now; the items in flight stay pending. Idempotent."""
    result = control.stop(db, user_id=int(current_user.id))
    _audit(request, current_user, {"action": "stop"})
    return _status(result, current_user)


@admin_router.put("/throttle", response_model=VoiceprintUpgradeStatus)
def set_upgrade_throttle(
    body: ThrottleRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_superuser),
) -> VoiceprintUpgradeStatus:
    """Set the run's duty cycle (5..100 %, 422 outside); it applies from the next step."""
    try:
        result = control.set_throttle(db, user_id=int(current_user.id), pct=body.pct)
    except control.InvalidThrottleError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Throttle must be between 5 and 100 percent",
        ) from exc
    _audit(request, current_user, {"action": "throttle", "pct": body.pct})
    return _status(result, current_user)


@admin_router.get(
    "/export.csv",
    response_class=StreamingResponse,
    responses=body_response("The run's skipped items or reviews as CSV.", "text/csv"),
)
def export_upgrade_csv(
    request: Request,
    kind: CsvKind = Query(..., description="skipped: skipped or failed items; review: reviews"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_superuser),
) -> StreamingResponse:
    """Stream the run's skipped items or reviews: uuids, status, reason, raw cosine, time.

    No names, titles or transcript text. Cursor-paged, so the size of the run never matters.
    """
    run_id = csv_export.newest_run_id(db)
    _audit(request, current_user, {"action": "export", "kind": kind.value})
    # Each page reads in its own short session: hold no pooled connection while streaming.
    db.close()
    return StreamingResponse(
        csv_export.iter_csv(run_id, kind),
        media_type="text/csv",
        headers={
            "Content-Disposition": attachment_header(f"voiceprint-upgrade-{kind.value}.csv"),
        },
    )


@router.get("/banner", response_model=VoiceprintUpgradeBanner)
def get_upgrade_banner(
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> VoiceprintUpgradeBanner:
    """Every user's banner: the run's state and percent, and how many reviews await them."""
    viewer = Viewer(
        id=int(ctx.user.id),
        tenant_org_id=ctx.org_id,
        admin_org_id=ctx.org_id if ctx.is_org_admin else None,
    )
    return VoiceprintUpgradeBanner.build(control.banner(db, viewer=viewer))
