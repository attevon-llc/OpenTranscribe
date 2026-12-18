"""``/org-admin/search-model``: an organization chooses its own embedding model (#978 SM-C).

The organization is the caller's own (``ctx.org_id``): there is no organization parameter, so an
administrator can move only their own tenant. Gating: ``require_org_admin`` plus the
``search.model_choice`` capability, mounted in ``api/router.py`` with no platform-admin bypass and
refused under a support-access grant. The community edition has no organizations (the key is off,
so the routes answer 404). The cancel and rollback routes act on the tenant's own open move, so a
run id never has to be guessed.
"""

from __future__ import annotations

import uuid as uuid_pkg

from fastapi import APIRouter
from fastapi import Depends
from sqlalchemy.orm import Session

from app.api.deps_context import require_org_admin
from app.api.endpoints.organizations.org_admin import org_id_of
from app.api.endpoints.search.search_spaces import REFUSAL_RESPONSES
from app.api.endpoints.search.search_spaces import cancel
from app.api.endpoints.search.search_spaces import refused
from app.api.endpoints.search.search_spaces import roll_back
from app.api.endpoints.search.search_spaces import start
from app.db.base import get_db
from app.schemas.search_spaces import LanguageMix
from app.schemas.search_spaces import MoveAccepted
from app.schemas.search_spaces import MoveActionAccepted
from app.schemas.search_spaces import StartMove
from app.schemas.search_spaces import TenantSearchModel
from app.services.access.request_context import RequestContext
from app.services.search import space_admin
from app.services.search import space_overview
from app.services.search.space_admin import MoveRefusedError

router = APIRouter()


@router.get("", response_model=TenantSearchModel)
def get_search_model(
    db: Session = Depends(get_db), ctx: RequestContext = Depends(require_org_admin)
) -> TenantSearchModel:
    """The organization's current space, the models it may pick, and its recent moves."""
    try:
        return space_admin.tenant_view(db, org_id_of(ctx))
    except MoveRefusedError as exc:
        raise refused(exc) from exc


@router.get("/language-mix", response_model=LanguageMix)
def get_language_mix(
    db: Session = Depends(get_db), ctx: RequestContext = Depends(require_org_admin)
) -> LanguageMix:
    """The language mix of the organization's files beside the committed model scores."""
    return space_overview.language_mix(db, org_id_of(ctx))


@router.put("", status_code=202, response_model=MoveAccepted, responses=REFUSAL_RESPONSES)
def start_search_model_move(
    body: StartMove,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> MoveAccepted:
    """Re-embed the organization's documents with another model, then switch to it."""
    return start(db, org_id_of(ctx), body.model_name, int(ctx.user.id))


def _open_run_uuid(db: Session, ctx: RequestContext) -> uuid_pkg.UUID:
    try:
        return space_admin.open_move_uuid(db, org_id_of(ctx))
    except MoveRefusedError as exc:
        raise refused(exc) from exc


@router.post(
    "/rollback", status_code=202, response_model=MoveActionAccepted, responses=REFUSAL_RESPONSES
)
def rollback_search_model_move(
    db: Session = Depends(get_db), ctx: RequestContext = Depends(require_org_admin)
) -> MoveActionAccepted:
    """Return the organization to its previous model (inside the retention window only)."""
    return roll_back(_open_run_uuid(db, ctx), int(ctx.user.id))


@router.post("/cancel", response_model=MoveActionAccepted, responses=REFUSAL_RESPONSES)
def cancel_search_model_move(
    db: Session = Depends(get_db), ctx: RequestContext = Depends(require_org_admin)
) -> MoveActionAccepted:
    """Stop the organization's move while it is still building."""
    return cancel(_open_run_uuid(db, ctx))
