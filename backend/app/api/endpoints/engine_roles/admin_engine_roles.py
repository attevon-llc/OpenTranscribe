"""Per-role engine health and the work waiting on each role (admin status page).

- ``GET /admin/engine-roles`` - ``{"roles": [...]}``, one entry per engine role.

Reads only. The probe behind it is the engine's TTL-cached ``/healthz`` (bounded 5 s); a sync
handler, so FastAPI runs it in the threadpool and the event loop is never held.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.endpoints.auth import get_current_admin_user
from app.db.base import get_db
from app.models.user import User
from app.services.engine_roles.status import role_status_report

router = APIRouter()


class EngineRoleStatus(BaseModel):
    """One engine role as the admin sees it.

    ``label`` and ``state_display`` are English display text; the SPA translates by ``role``
    and ``state`` and falls back to them. ``detail`` is the engine's own reason, operators only.
    """

    role: str
    label: str
    ready: bool
    state: str
    state_display: str
    detail: str | None = None
    waiting: int


class EngineRolesResponse(BaseModel):
    """Every role, in the engine contract's order."""

    roles: list[EngineRoleStatus]


@router.get("", response_model=EngineRolesResponse)
def get_engine_roles(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> EngineRolesResponse:
    """Each engine role's health and how many tasks wait on it."""
    return EngineRolesResponse(
        roles=[EngineRoleStatus(**entry) for entry in role_status_report(db)]
    )
