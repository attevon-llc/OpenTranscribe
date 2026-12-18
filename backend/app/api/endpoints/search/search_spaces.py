"""Platform admin control of tenant moves between embedding spaces (#978 SM-C).

Thin handlers over ``services/search/space_admin.py``; the move runs in Celery
(``tasks/tenant_move_task.py``). The gate is the rebuild's (#627): ``get_current_admin_user``
plus the deployment-scope right, mounted refused under a support grant. A platform admin starts
the PERSONAL scope's move here; an organization's own move is
``/org-admin/search-model`` (its admin's right, never a platform one).
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_admin_user
from app.db.base import get_db
from app.models.user import User
from app.schemas.search_spaces import AllowListUpdate
from app.schemas.search_spaces import MoveAccepted
from app.schemas.search_spaces import MoveActionAccepted
from app.schemas.search_spaces import MoveRefusal
from app.schemas.search_spaces import SearchSpacesOverview
from app.schemas.search_spaces import SpaceRunPage
from app.schemas.search_spaces import StartMove
from app.services.access.request_context import RequestContext
from app.services.search import space_admin
from app.services.search import space_overview
from app.services.search.space_admin import MoveRefusedError

logger = logging.getLogger(__name__)

router = APIRouter()

_SCOPE = "Moving a search space"
_UNAVAILABLE = "The search index could not be read. Check that OpenSearch is running."
_NOT_QUEUED = "The move could not be queued. Restore the broker."

REFUSAL_RESPONSES: dict[int | str, dict[str, object]] = {
    409: {"model": MoveRefusal, "description": "Refused: one fixed sentence per reason."}
}


class MoveQueueError(RuntimeError):
    """The broker could not take the task (HTTP 503). The message never carries the broker URL."""


def queue(task: Any, *args: Any, **kwargs: Any) -> str:
    """Publish ``task``; a broker failure is logged here and reported without its text (#891)."""
    try:
        return str(task.delay(*args, **kwargs).id)
    except Exception as exc:  # kombu's errors can quote a credential-bearing URL
        logger.exception("Could not queue %s", getattr(task, "name", task))
        raise MoveQueueError(_NOT_QUEUED) from exc


def start(db: Session, organization_id: int | None, model_name: str, user_id: int) -> MoveAccepted:
    """Validate a move (409 on a refusal, 503 when the cluster or the broker is down), queue it."""
    from app.tasks.search.tenant_move_task import start_tenant_move_task

    try:
        space_admin.plan_start(db, organization_id, model_name, user_id)
        task_id = queue(
            start_tenant_move_task,
            organization_id=organization_id,
            model_name=model_name,
            triggered_by=user_id,
        )
    except MoveRefusedError as exc:
        raise refused(exc) from exc
    except OpenSearchException as exc:
        logger.warning("Could not size the move: %s", exc)
        raise HTTPException(status_code=503, detail=_UNAVAILABLE) from exc
    except MoveQueueError as exc:
        raise HTTPException(status_code=503, detail=_NOT_QUEUED) from exc
    return MoveAccepted(task_id=task_id)


def roll_back(run_uuid: uuid_pkg.UUID, user_id: int) -> MoveActionAccepted:
    """Claim a rollback (409 on a refusal) and queue it (503 when the broker is down)."""
    from app.tasks.search.tenant_move_task import rollback_tenant_move_task

    try:
        run_id = space_admin.claim_rollback(run_uuid, user_id, served=space_admin.served_registry())
        queue(rollback_tenant_move_task, run_id)
    except MoveRefusedError as exc:
        raise refused(exc) from exc
    except MoveQueueError as exc:
        raise HTTPException(status_code=503, detail=_NOT_QUEUED) from exc
    return MoveActionAccepted(status="queued", run_uuid=run_uuid)


def cancel(run_uuid: uuid_pkg.UUID) -> MoveActionAccepted:
    """Cancel a move that is still building (409 on a refusal, 503 when the cluster is down)."""
    try:
        space_admin.cancel_move(run_uuid)
    except MoveRefusedError as exc:
        raise refused(exc) from exc
    except OpenSearchException as exc:
        logger.error("Cancelling move %s failed: %s", run_uuid, exc)
        raise HTTPException(status_code=503, detail=_UNAVAILABLE) from exc
    return MoveActionAccepted(status="cancelled", run_uuid=run_uuid)


def refused(exc: MoveRefusedError) -> HTTPException:
    """The typed 409 of a refused request (``MoveRefusal``)."""
    return HTTPException(status_code=409, detail={"reason": exc.reason, "message": str(exc)})


@router.get("/spaces", response_model=SearchSpacesOverview)
def get_search_spaces(
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> SearchSpacesOverview:
    """Served models, every recent space with its health and size, and the allow-list."""
    ctx.bypass.require_deployment_scope(_SCOPE)
    return space_overview.overview(db, space_admin.served_registry())


@router.put(
    "/allowed-models",
    response_model=list[str],
    responses=REFUSAL_RESPONSES,
)
def set_allowed_models(
    body: AllowListUpdate,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> list[str]:
    """Choose the catalog models organization admins may pick from (409 on an unknown name)."""
    ctx.bypass.require_deployment_scope(_SCOPE)
    try:
        stored = space_overview.set_allow_list(db, body.models)
    except MoveRefusedError as exc:
        raise refused(exc) from exc
    db.commit()
    return stored


@router.get("/space-runs", response_model=SpaceRunPage)
def list_space_runs(
    cursor: uuid_pkg.UUID | None = Query(
        None, description="uuid of the last run of the previous page"
    ),
    limit: int = Query(20, ge=1, le=space_admin.PAGE_MAX),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> SpaceRunPage:
    """Every rebuild, copy and tenant move, newest first, cursor-paged."""
    ctx.bypass.require_deployment_scope(_SCOPE)
    return space_admin.run_page(db, cursor, limit)


@router.put(
    "/personal-model",
    status_code=202,
    response_model=MoveAccepted,
    responses=REFUSAL_RESPONSES,
)
def move_personal_scope(
    body: StartMove,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> MoveAccepted:
    """Move the personal scope's documents to another embedding model (a tenant move)."""
    ctx.bypass.require_deployment_scope(_SCOPE)
    return start(db, None, body.model_name, current_user.id)


@router.post(
    "/space-runs/{run_uuid}/rollback",
    status_code=202,
    response_model=MoveActionAccepted,
    responses=REFUSAL_RESPONSES,
)
def rollback_space_run(
    run_uuid: uuid_pkg.UUID,
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> MoveActionAccepted:
    """Return a tenant to its previous space (inside the retention window only)."""
    ctx.bypass.require_deployment_scope(_SCOPE)
    return roll_back(run_uuid, current_user.id)


@router.post(
    "/space-runs/{run_uuid}/cancel",
    response_model=MoveActionAccepted,
    responses=REFUSAL_RESPONSES,
)
def cancel_space_run(
    run_uuid: uuid_pkg.UUID,
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> MoveActionAccepted:
    """Stop a move that is still building; its copy in the target space is removed."""
    ctx.bypass.require_deployment_scope(_SCOPE)
    return cancel(run_uuid)
