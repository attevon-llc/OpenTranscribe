"""The admin side of tenant moves: validate a request, start it, cancel it, roll it back, show it.

Thin API handlers call this (``api/endpoints/search_spaces.py``, ``org_admin_search_model.py``);
the move itself is ``tenant_move.py`` / ``tenant_move_end.py`` and runs in Celery
(``tasks/tenant_move_task.py``). Every refusal is a :class:`MoveRefusedError` with a fixed
sentence per reason (HTTP 409): no raw error text reaches a client.

Validation is the ``space_registry`` rules (catalog, allow-list, served, bound on spaces) plus
what only a move knows: per-tenant models need the remote provider, the tenant must not already
be moving, no rebuild may hold the slot, and the copy must fit the disk (sized by the tenant's
share of the index, not the whole index).
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.schemas.search_spaces import SpaceRef
from app.schemas.search_spaces import SpaceRun
from app.schemas.search_spaces import SpaceRunPage
from app.schemas.search_spaces import TenantSearchModel
from app.services.embeddings import registry
from app.services.embeddings.endpoint import remote_endpoints
from app.services.embeddings.truncation import tokenizer_sha256
from app.services.embeddings.types import PROVIDER_REMOTE
from app.services.search import chunk_rebuild_run as runs
from app.services.search import rebuild_run_queries
from app.services.search import space_queries
from app.services.search import space_registry
from app.services.search import tenant_move
from app.services.search import tenant_move_db as move_db
from app.services.search import tenant_move_end
from app.services.search import tenant_move_queries
from app.services.search.chunk_rebuild_run import RUN_KIND_TENANT_MOVE
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.space_registry import ModelSelectionRefusedError
from app.services.search.tenant_move import MoveRequest

logger = logging.getLogger(__name__)

PAGE_MAX = 50

REFUSAL_TEXT = {
    **space_registry.REFUSAL_TEXT,
    "provider_not_remote": "Per-tenant embedding models need SEARCH_EMBEDDING_PROVIDER=remote.",
    "same_space": "The tenant already uses that embedding model.",
    "move_open": "A move of this tenant is already in progress or inside its retention window.",
    "run_in_progress": "A search index rebuild or move is already in progress.",
    "disk_short": (
        "The move needs a copy of the tenant's search documents, and that copy would put the "
        "OpenSearch disk past its high watermark. Free disk space first."
    ),
    "no_tenant_space": "The tenant has no search space assigned.",
    "not_in_window": "Only a move inside its retention window can be rolled back.",
    "source_unavailable": "The previous embedding model is no longer served, so it cannot be restored.",
    "tenant_changed": "The tenant no longer uses the space this move chose.",
    "not_cancellable": "Only a move that is still building can be cancelled.",
    "not_a_move": "That run is not a tenant move.",
}


class MoveRefusedError(ValueError):
    """A request was refused (HTTP 409). ``reason`` is a ``MoveRefusalReason``."""

    def __init__(self, reason: str) -> None:
        """Carry the refusal ``reason`` (a key of ``REFUSAL_TEXT``)."""
        super().__init__(REFUSAL_TEXT[reason])
        self.reason = reason


def served_registry() -> registry.ServedRegistry:
    """What the configured embedding servers serve now (bounded HTTP timeouts per server)."""
    endpoints = remote_endpoints()
    return registry.discover(
        list(endpoints.urls),
        probe=registry.HttpServerProbe(endpoints.api_key),
        tokenizer_sha=tokenizer_sha256,
    )


def _personal_catalog_model(db: Session) -> str:
    personal = space_queries.tenant_space(db, None)
    return f"huggingface/{personal.spec.get('model', '')}" if personal else ""


def allowed_models(db: Session, organization_id: int | None) -> list[str]:
    """Return the catalog models this tenant's admin may pick.

    Everything served, for the personal scope, which only a platform admin changes.
    """
    if organization_id is None:
        return list(OPENSEARCH_EMBEDDING_MODELS)
    return space_registry.effective_allow_list(
        space_queries.allowed_models(db), _personal_catalog_model(db)
    )


def plan_move(
    db: Session,
    organization_id: int | None,
    model_name: str,
    triggered_by: int | None,
    *,
    served: registry.ServedRegistry,
) -> MoveRequest:
    """Validate a move request and name its target space.

    Raises:
        MoveRefusedError: any refusal of section 10.5 step 1 (the disk is checked by
            :func:`check_disk`, which needs the cluster).
    """
    if settings.SEARCH_EMBEDDING_PROVIDER != PROVIDER_REMOTE:
        raise MoveRefusedError("provider_not_remote")
    tenant = space_queries.tenant_space(db, organization_id)
    if tenant is None:
        raise MoveRefusedError("no_tenant_space")
    try:
        selection = space_registry.select_model(
            model_name,
            allow_list=allowed_models(db, organization_id),
            served=served,
            live_space_keys=[s.space_key for s in space_queries.spaces_live(db)],
        )
    except ModelSelectionRefusedError as exc:
        raise MoveRefusedError(exc.reason) from exc
    if selection.space_key == tenant.space_key:
        raise MoveRefusedError("same_space")
    if tenant_move_queries.open_move(db, organization_id) is not None:
        raise MoveRefusedError("move_open")
    if rebuild_run_queries.active_run(db) is not None:
        raise MoveRefusedError("run_in_progress")
    return MoveRequest(organization_id, model_name, selection.space_identity, triggered_by)


def check_disk(organization_id: int | None, source_index: str) -> None:
    """Refuse when the tenant's share of ``source_index`` would not fit beside it.

    Raises:
        MoveRefusedError: ``disk_short``.
        OpenSearchException: the cluster could not answer (the caller reports it as unavailable).
    """
    from app.services.opensearch_service import client as os_client
    from app.services.search.chunk_rebuild_disk import disk_refusal

    client = os_client.opensearch_client
    if client is None:
        return
    tenant_docs = int(
        client.count(
            index=source_index,
            body={"query": {"bool": {"filter": tenant_move.tenant_filters(organization_id)}}},
        )["count"]
    )
    total_docs = int(client.count(index=source_index)["count"])
    if total_docs == 0 or tenant_docs == 0:
        return
    if disk_refusal(client, source_index, share=min(tenant_docs / total_docs, 0.999)):
        raise MoveRefusedError("disk_short")


def source_index_of(organization_id: int | None) -> str | None:
    """The concrete index the tenant reads today (its family's live index)."""
    from app.services.search import chunk_index_topology as topology
    from app.services.search.space_routing import resolve

    return topology.live_index(space_key=resolve(organization_id).family)


def plan_start(
    db: Session, organization_id: int | None, model_name: str, triggered_by: int | None
) -> None:
    """Validate a move request completely (models, tenant, slot, disk); the caller then queues it.

    Raises:
        MoveRefusedError: the request is refused (409).
        OpenSearchException: the cluster could not be asked about the disk.
    """
    plan_move(db, organization_id, model_name, triggered_by, served=served_registry())
    source_index = source_index_of(organization_id)
    if source_index is None:
        raise MoveRefusedError("no_tenant_space")
    check_disk(organization_id, source_index)


def _move_run(run_uuid: uuid_pkg.UUID) -> runs.RebuildRun:
    run = runs.load_run(str(run_uuid))
    if run is None or run.kind != RUN_KIND_TENANT_MOVE:
        raise MoveRefusedError("not_a_move")
    return run


def open_move_uuid(db: Session, organization_id: int | None) -> uuid_pkg.UUID:
    """The public id of the tenant's own open move.

    Raises:
        MoveRefusedError: ``not_a_move`` when the tenant has none.
    """
    run = tenant_move_queries.open_move(db, organization_id)
    if run is None:
        raise MoveRefusedError("not_a_move")
    return run.uuid


def cancel_move(run_uuid: uuid_pkg.UUID) -> None:
    """Cancel a move that is still building (its copy in the target is removed).

    Raises:
        MoveRefusedError: ``not_a_move`` or ``not_cancellable``.
    """
    run = _move_run(run_uuid)
    try:
        tenant_move.cancel(run)
    except RebuildConflictError as exc:
        raise MoveRefusedError("not_cancellable") from exc


def claim_rollback(
    run_uuid: uuid_pkg.UUID, actor: int | None, *, served: registry.ServedRegistry
) -> str:
    """Claim a rollback (the slot and the tenant); returns the run id the caller queues.

    The previous model must still be served. A claim whose task is never queued is re-driven by
    the hourly maintenance once its heartbeat expires.

    Raises:
        MoveRefusedError: ``not_a_move``, ``not_in_window``, ``source_unavailable``,
            ``tenant_changed`` or ``run_in_progress``.
    """
    from app.services.embeddings.space import identity_from_meta

    run = _move_run(run_uuid)
    if run.state != RebuildState.SWAPPED.value:
        raise MoveRefusedError("not_in_window")
    source = move_db.space_by_id(run.source_space_id or 0)
    wanted = identity_from_meta({"embedding": source.spec}) if source else None
    if wanted is None or not served.serving(wanted):
        raise MoveRefusedError("source_unavailable")
    try:
        tenant_move_end.begin_rollback(run, actor)
    except RebuildConflictError as exc:
        busy = str(exc) == tenant_move_end.SLOT_BUSY
        raise MoveRefusedError("run_in_progress" if busy else "tenant_changed") from exc
    return run.run_id


# --------------------------------------------------------------------------------------
# Views
# --------------------------------------------------------------------------------------


def space_ref(space: Any) -> SpaceRef:
    """Describe a space row as the plain ``SpaceRef`` the API returns."""
    return SpaceRef(
        uuid=space.uuid,
        space_key=space.space_key,
        model=space.spec.get("model", ""),
        dimension=int(space.spec.get("dimension", 0)),
        state=space.state,
    )


def _view(row: Any, spaces: dict[int, Any], orgs: dict[int, uuid_pkg.UUID]) -> SpaceRun:
    swapped = row.state == RebuildState.SWAPPED.value
    is_move = row.kind == RUN_KIND_TENANT_MOVE
    ends = None
    if swapped and row.swapped_at is not None:
        from datetime import timedelta

        ends = row.swapped_at + timedelta(hours=settings.SEARCH_INDEX_ROLLBACK_RETENTION_HOURS)
    return SpaceRun(
        uuid=row.uuid,
        kind=row.kind,
        state=row.state,
        organization_uuid=orgs.get(row.organization_id) if row.organization_id else None,
        source_space=space_ref(spaces[row.source_space_id])
        if row.source_space_id in spaces
        else None,
        target_space=space_ref(spaces[row.target_space_id])
        if row.target_space_id in spaces
        else None,
        created_at=row.created_at,
        swapped_at=row.swapped_at,
        finished_at=row.finished_at,
        retention_ends_at=ends,
        total_batches=row.total_batches,
        error=row.error,
        can_cancel=is_move and row.state == RebuildState.BUILDING.value,
        can_rollback=is_move and swapped,
    )


def _views(db: Session, rows: list[Any]) -> list[SpaceRun]:
    """Views of a page of runs with two set reads (spaces, organizations), never one per row."""
    space_ids = {i for r in rows for i in (r.source_space_id, r.target_space_id) if i is not None}
    org_ids = {r.organization_id for r in rows if r.organization_id is not None}
    spaces = tenant_move_queries.spaces_by_ids(db, space_ids)
    orgs = tenant_move_queries.organization_uuids(db, org_ids)
    return [_view(r, spaces, orgs) for r in rows]


def run_page(db: Session, cursor: uuid_pkg.UUID | None, limit: int) -> SpaceRunPage:
    """Every run, newest first, keyset-paged; the cursor is the last run's public id."""
    limit = min(max(limit, 1), PAGE_MAX)
    before = None
    if cursor is not None:
        anchor = rebuild_run_queries.get_run(db, cursor)
        if anchor is not None:
            before = (anchor.created_at, anchor.id)
    rows = rebuild_run_queries.list_runs(db, before=before, limit=limit + 1)
    page = rows[:limit]
    return SpaceRunPage(
        runs=_views(db, page), next_cursor=page[-1].uuid if len(rows) > limit and page else None
    )


def tenant_view(db: Session, organization_id: int | None) -> TenantSearchModel:
    """Where the tenant is, what it may pick, and how its moves went."""
    tenant = space_queries.tenant_space(db, organization_id)
    if tenant is None:
        raise MoveRefusedError("no_tenant_space")
    current = tenant_move_queries.space_by_id(db, tenant.space_id)
    if current is None:
        raise MoveRefusedError("no_tenant_space")
    history = tenant_move_queries.tenant_runs(db, organization_id, before=None, limit=10)
    open_row = tenant_move_queries.open_move(db, organization_id)
    return TenantSearchModel(
        current_space=space_ref(current),
        allowed_models=allowed_models(db, organization_id),
        open_run=_views(db, [open_row])[0] if open_row is not None else None,
        recent_runs=_views(db, history),
    )
