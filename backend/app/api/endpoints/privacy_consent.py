"""``/privacy/notices`` and ``/admin/privacy-notices``: the consent notices (issue #1132).

Routers, mounted in ``api/router.py``:

* ``user_router`` (``/privacy``, any signed-in user): the notices in force, so a consent dialog can
  show the text and send back what it showed.
* ``notices_admin_router`` (``/admin/privacy-notices``, super_admin): set or clear the operator's
  own text for a notice. Under ``/admin``, so a support-access grant is refused by prefix.

Every shipped text is a template, not legal advice; counsel to review. Contract and error codes:
``app.schemas.privacy_consent``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import status
from sqlalchemy.orm import Session

from app.api.endpoints.auth import get_current_active_superuser
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.db.base import get_db
from app.models.user import User
from app.schemas.privacy_consent import NoticeOut
from app.schemas.privacy_consent import NoticeOverrideIn
from app.services.privacy import notices

user_router = APIRouter()
notices_admin_router = APIRouter()

SuperAdmin = Annotated[User, Depends(get_current_active_superuser)]


def _notice_error(exc: notices.NoticeError) -> HTTPException:
    """The notice error as its HTTP form: the stable code only, never the text."""
    return HTTPException(status_code=exc.status, detail={"code": exc.code})


def _out(notice: notices.Notice) -> NoticeOut:
    return NoticeOut(
        key=notice.key,
        version=notice.version,
        sha256=notice.sha256,
        title=notice.title,
        purpose=notice.purpose,
        markdown=notice.markdown,
        source=notice.source,
        locale=notice.locale,
    )


def _audit_notice_change(
    request: Request, actor: User, notice: notices.Notice, action: str
) -> None:
    source_ip, user_agent = _get_client_info(request)
    audit_logger.log(
        event_type=AuditEventType.PRIVACY_NOTICE_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        user_id=actor.id,
        username=str(actor.email),
        source_ip=source_ip,
        user_agent=user_agent,
        details={
            "notice": notice.key,
            "action": action,
            "version": notice.version,
            "sha256": notice.sha256,
        },
    )


@user_router.get("/notices", response_model=list[NoticeOut])
def list_notices(
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_active_user),
) -> list[NoticeOut]:
    """Every consent notice in force: the operator's text where set, else the shipped template."""
    return [_out(n) for n in notices.effective_notices(db)]


@notices_admin_router.put(
    "/{key}",
    response_model=NoticeOut,
    responses={
        404: {"description": "unknown_notice."},
        409: {"description": "version_exists: that version was already served with other text."},
        422: {"description": "invalid_notice: empty or over its bounds."},
    },
)
def put_notice(
    key: str,
    body: NoticeOverrideIn,
    request: Request,
    actor: SuperAdmin,
    db: Session = Depends(get_db),
) -> NoticeOut:
    """Replace the text of a notice with the operator's own. Audited as privacy.notice.change."""
    try:
        notice = notices.set_override(db, key, body.version, body.markdown)
    except notices.NoticeError as exc:
        raise _notice_error(exc) from exc
    _audit_notice_change(request, actor, notice, "set")
    return _out(notice)


@notices_admin_router.delete(
    "/{key}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "unknown_notice."}},
)
def delete_notice(
    key: str, request: Request, actor: SuperAdmin, db: Session = Depends(get_db)
) -> Response:
    """Go back to the shipped template. Audited as privacy.notice.change."""
    try:
        notice = notices.clear_override(db, key)
    except notices.NoticeError as exc:
        raise _notice_error(exc) from exc
    _audit_notice_change(request, actor, notice, "clear")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
