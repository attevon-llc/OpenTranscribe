"""Short database sessions of a tenant move (#978 SM-C): one session per call, plain data out.

The move's decisions (``tenant_move.py``) and its Celery side (``tasks/tenant_move_task.py``)
talk to Postgres only through these functions, so no session is ever open across an OpenSearch
call and a unit test replaces the whole seam with one fake. The SQL is in
``tenant_move_queries``, ``space_queries`` and ``rebuild_run_queries``.
"""

from __future__ import annotations

import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.db.session_utils import session_scope
from app.services.search import space_queries as spaces
from app.services.search import tenant_move_queries as queries
from app.services.search.space_queries import TenantSpace
from app.services.search.tenant_move_queries import FileStanding


@dataclass(frozen=True)
class SpaceRow:
    """A ``search_embedding_space`` row as plain data."""

    id: int
    uuid: uuid_pkg.UUID
    space_key: str
    state: str
    spec: dict[str, Any]


@dataclass(frozen=True)
class FlipResult:
    """Outcome of :func:`flip`: whether it applied, and the organizations it pinned first."""

    applied: bool
    pinned_organizations: list[int]


def _row(space: Any) -> SpaceRow:
    return SpaceRow(space.id, space.uuid, space.space_key, space.state, dict(space.spec))


def tenant(organization_id: int | None) -> TenantSpace | None:
    """The tenant's space assignment, straight from Postgres (never the cache)."""
    with session_scope() as db:
        return spaces.tenant_space(db, organization_id)


def pin_tenant(organization_id: int | None) -> list[int]:
    """Make the organizations a move would drag along independent of it; returns the new rows.

    An organization is pinned to the space it uses now (``ensure_organization_row``). The
    personal scope pins every organization that still follows it, because the personal row's
    flip would otherwise move their reads without a copy of their documents.
    """
    with session_scope() as db:
        if organization_id is not None:
            created = spaces.ensure_organization_row(db, organization_id)
            return [organization_id] if created else []
        personal = spaces.tenant_space(db, None)
        if personal is None:
            raise LookupError("search_tenant_space has no personal row")
        return queries.pin_unassigned_organizations(db, personal.space_id)


def space_by_key(space_key: str) -> SpaceRow | None:
    """The space with this key, or None."""
    with session_scope() as db:
        found = spaces.space_by_key(db, space_key)
        return _row(found) if found is not None else None


def space_by_id(space_id: int) -> SpaceRow | None:
    """The space with this id, or None."""
    with session_scope() as db:
        found = queries.space_by_id(db, space_id)
        return _row(found) if found is not None else None


def open_space(space_key: str, spec: dict[str, Any]) -> SpaceRow:
    """The row of a space about to receive a tenant.

    Created ``building``, or taken back from ``retired`` (its indices were deleted; the key is the
    same model fingerprint again).
    """
    with session_scope() as db:
        found = spaces.space_by_key(db, space_key)
        if found is None:
            return _row(spaces.insert_space(db, space_key=space_key, spec=spec, state="building"))
        if found.state in ("retired", "retiring"):
            spaces.update_space(db, space_key, state="building", retired_at=None)
            db.refresh(found)
        return _row(found)


def set_space_state(space_key: str, state: str) -> None:
    """Set a space's state, stamping ``retired_at`` when it becomes ``retired``."""
    from sqlalchemy import func

    with session_scope() as db:
        retired = func.now() if state == "retired" else None
        spaces.update_space(db, space_key, state=state, retired_at=retired)


def claim_pending(organization_id: int | None, space_id: int, user_id: int | None) -> bool:
    """Claim the tenant for a move; False when a move is already pending."""
    with session_scope() as db:
        return spaces.assign_pending(db, organization_id, space_id, user_id)


def clear_pending(organization_id: int | None, space_id: int) -> bool:
    """Release the tenant's pending space; False when none was reserved."""
    with session_scope() as db:
        return queries.clear_pending(db, organization_id, space_id)


def flip(
    organization_id: int | None, expected_generation: int, *, target_space_id: int
) -> FlipResult:
    """Make the pending space the tenant's space, in ONE transaction.

    The target space goes ``live`` in the same commit (a space with a tenant is live), and for the
    personal scope every organization still following it is pinned first. The compare-and-set
    on ``generation`` is ``space_queries.flip``.
    """
    with session_scope() as db:
        pinned: list[int] = []
        if organization_id is None:
            current = spaces.tenant_space(db, None)
            if current is not None:
                pinned = queries.pin_unassigned_organizations(db, current.space_id)
        applied = spaces.flip(db, organization_id, expected_generation)
        if not applied:
            db.rollback()
            return FlipResult(False, [])
        target = queries.space_by_id(db, target_space_id)
        if target is not None and target.state != "live":
            spaces.update_space(db, target.space_key, state="live")
        return FlipResult(True, pinned)


def tenants_on(space_id: int) -> int:
    """Number of tenants currently served from the space."""
    with session_scope() as db:
        return spaces.tenant_count(db, space_id)


def open_move_run_id(organization_id: int | None) -> str | None:
    """UUID of the tenant's open move run, or None."""
    with session_scope() as db:
        run = queries.open_move(db, organization_id)
        return str(run.uuid) if run is not None else None


@dataclass(frozen=True)
class SwappedMove:
    """A move inside its rollback window, as plain data."""

    run_id: str
    organization_id: int | None
    source_space_id: int | None
    target_space_id: int | None
    swapped_at: datetime | None


def swapped_moves(limit: int = 200) -> list[SwappedMove]:
    """The most recent moves still inside their rollback window, at most ``limit``."""
    with session_scope() as db:
        return [
            SwappedMove(
                str(r.uuid), r.organization_id, r.source_space_id, r.target_space_id, r.swapped_at
            )
            for r in queries.swapped_moves(db, limit=limit)
        ]


def corpus_bounds(organization_id: int | None) -> tuple[int, int]:
    """``(highest completed file id, how many completed files)`` of the tenant."""
    with session_scope() as db:
        return queries.corpus_bounds(db, organization_id)


def completed_ids_after(
    organization_id: int | None, *, last_id: int, max_id: int, limit: int
) -> list[int]:
    """Completed file ids after ``last_id`` up to ``max_id``, at most ``limit``, ascending."""
    with session_scope() as db:
        return queries.completed_ids_after(
            db, organization_id, last_id=last_id, max_id=max_id, limit=limit
        )


def file_standing(file_uuids: list[str]) -> dict[str, FileStanding]:
    """What Postgres says about each named file, keyed by UUID; a missing UUID has no row."""
    with session_scope() as db:
        return queries.file_standing(db, file_uuids)
