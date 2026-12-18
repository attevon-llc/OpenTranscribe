"""Repository layer of the vector spaces and tenant assignment (#978 SM-A). All of its SQL.

Tables ``search_embedding_space`` and ``search_tenant_space`` (v476) plus the one aggregate over
``media_file`` the model picker needs. Each function takes the caller's session and never
commits; every query names the index it uses
(``tests/unit/search/test_space_query_plans.py`` reads the plans). The run history is the existing
``rebuild_run_queries.list_runs`` (keyset on ``(created_at, id)``): the run table is shared, so
its reader is too.
"""

from __future__ import annotations

import json
import uuid as uuid_pkg
from dataclasses import dataclass
from dataclasses import replace
from typing import Any
from typing import cast

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.models.media import MediaFile
from app.models.search_embedding_space import SearchEmbeddingSpace
from app.models.search_embedding_space import SearchTenantSpace
from app.models.system_settings import SystemSettings

#: DB-backed (admin UI, no restart): the catalog models organization admins may pick from.
ALLOWED_MODELS_KEY = "search.embedding_allowed_models"

#: Columns of a space a caller may move after it was created.
MUTABLE_SPACE_COLUMNS = frozenset({"state", "retired_at"})


@dataclass(frozen=True)
class TenantSpace:
    """A tenant's assignment joined to its space (plain data, safe to cache).

    Attributes:
        organization_id: ``None`` for the personal scope.
        explicit: The tenant has its own row; ``False`` means it uses the personal row's space.
        space_id: Integer key of the space (internal).
        space_uuid: Public id of the space.
        space_key: The space's name in aliases and indices.
        spec: The space's ``_meta.embedding`` block.
        pending_space_id: Target of a running move, or ``None``.
        generation: The flip's compare-and-set token.
    """

    organization_id: int | None
    explicit: bool
    space_id: int
    space_uuid: uuid_pkg.UUID
    space_key: str
    spec: dict[str, Any]
    pending_space_id: int | None
    generation: int


def _tenant(organization_id: int | None) -> ColumnElement[bool]:
    """The predicate selecting one tenant's row (NULL is the personal scope)."""
    return (
        SearchTenantSpace.organization_id == organization_id
        if organization_id is not None
        else SearchTenantSpace.organization_id.is_(None)
    )


def _assignment(db: Session, organization_id: int | None) -> TenantSpace | None:
    """One tenant's own row joined to its space.

    Index: ``uq_search_tenant_space_org`` (organization) or ``uq_search_tenant_space_personal``
    (personal), then the space's primary key.
    """
    row = db.execute(
        select(SearchTenantSpace, SearchEmbeddingSpace)
        .join(SearchEmbeddingSpace, SearchEmbeddingSpace.id == SearchTenantSpace.space_id)
        .where(_tenant(organization_id))
    ).one_or_none()
    if row is None:
        return None
    assignment, space = row
    return TenantSpace(
        organization_id=assignment.organization_id,
        explicit=True,
        space_id=space.id,
        space_uuid=space.uuid,
        space_key=space.space_key,
        spec=space.spec,
        pending_space_id=assignment.pending_space_id,
        generation=assignment.generation,
    )


def tenant_space(db: Session, organization_id: int | None) -> TenantSpace | None:
    """The space a tenant reads and writes; an organization without a row gets the personal one.

    ``None`` only when not even the personal row exists (the seed of v476 was removed).
    """
    own = _assignment(db, organization_id)
    if own is not None or organization_id is None:
        return own
    personal = _assignment(db, None)
    if personal is None:
        return None
    return replace(personal, organization_id=organization_id, explicit=False)


def spaces_live(db: Session) -> list[SearchEmbeddingSpace]:
    """Every live space, oldest first. Index: ``ix_search_embedding_space_live`` (partial).

    Bounded by ``SEARCH_EMBEDDING_MAX_SPACES`` (default 3), so it is one small read.
    """
    return list(
        db.execute(
            select(SearchEmbeddingSpace)
            .where(SearchEmbeddingSpace.state == "live")
            .order_by(SearchEmbeddingSpace.id)
        ).scalars()
    )


def space_by_key(db: Session, space_key: str) -> SearchEmbeddingSpace | None:
    """One space by key. Index: ``uq_search_embedding_space_key``."""
    return db.execute(
        select(SearchEmbeddingSpace).where(SearchEmbeddingSpace.space_key == space_key)
    ).scalar_one_or_none()


def insert_space(
    db: Session, *, space_key: str, spec: dict[str, Any], state: str = "building"
) -> SearchEmbeddingSpace:
    """Insert one space.

    Raises:
        IntegrityError: the key exists (``uq_search_embedding_space_key``) or ``state`` is
            outside the CHECKed set.
    """
    row = SearchEmbeddingSpace(space_key=space_key, spec=spec, state=state)
    db.add(row)
    db.flush()
    return row


def update_space(db: Session, key: str, **values: Any) -> int:
    """Move the mutable columns of one space. Index: ``uq_search_embedding_space_key``.

    Raises:
        ValueError: a column outside :data:`MUTABLE_SPACE_COLUMNS` was named.
    """
    unknown = set(values) - MUTABLE_SPACE_COLUMNS
    if unknown:
        raise ValueError(f"Not mutable on a space: {sorted(unknown)}")
    result = cast(
        CursorResult[Any],
        db.execute(
            update(SearchEmbeddingSpace)
            .where(SearchEmbeddingSpace.space_key == key)
            .values(**values)
        ),
    )
    return int(result.rowcount or 0)


def tenant_count(db: Session, space_id: int) -> int:
    """Tenants whose current space is ``space_id`` (a space with none can retire).

    Index: ``ix_search_tenant_space_space``.
    """
    return int(
        db.execute(
            select(func.count(SearchTenantSpace.id)).where(SearchTenantSpace.space_id == space_id)
        ).scalar_one()
    )


def ensure_organization_row(db: Session, organization_id: int) -> bool:
    """Give an organization its own row, on the personal row's space (idempotent).

    Index: ``uq_search_tenant_space_personal`` for the source row; the insert is guarded by
    ``uq_search_tenant_space_org``. Returns whether a row was created.

    Raises:
        LookupError: there is no personal row to copy.
    """
    if _assignment(db, organization_id) is not None:
        return False
    personal = _assignment(db, None)
    if personal is None:
        raise LookupError("search_tenant_space has no personal row")
    # A concurrent creator hits the partial unique index; DO NOTHING absorbs it.
    stmt = (
        pg_insert(SearchTenantSpace)
        .values(uuid=uuid_pkg.uuid4(), organization_id=organization_id, space_id=personal.space_id)
        .on_conflict_do_nothing(
            index_elements=[SearchTenantSpace.organization_id],
            index_where=SearchTenantSpace.organization_id.is_not(None),
        )
    )
    result = cast(CursorResult[Any], db.execute(stmt))
    return bool(result.rowcount)


def assign_pending(
    db: Session, organization_id: int | None, pending_space_id: int, user_id: int | None
) -> bool:
    """Claim a tenant for a move: set ``pending_space_id`` if none is pending.

    Index: the tenant's unique partial index. Returns ``False`` when a move is already pending
    (or the tenant has no row: call :func:`ensure_organization_row` first).
    """
    result = cast(
        CursorResult[Any],
        db.execute(
            update(SearchTenantSpace)
            .where(_tenant(organization_id), SearchTenantSpace.pending_space_id.is_(None))
            .values(
                pending_space_id=pending_space_id,
                updated_by_user_id=user_id,
                updated_at=func.now(),
            )
        ),
    )
    return result.rowcount == 1


def flip(db: Session, organization_id: int | None, expected_generation: int) -> bool:
    """Make the pending space the tenant's space, if nobody flipped in between.

    One compare-and-set ``UPDATE``: it applies only while ``generation`` still equals
    ``expected_generation`` and a move is pending, and bumps it. Run it inside the caller's
    transaction, then bump the Redis counter. Index: the tenant's unique partial index.
    """
    result = cast(
        CursorResult[Any],
        db.execute(
            update(SearchTenantSpace)
            .where(
                _tenant(organization_id),
                SearchTenantSpace.generation == expected_generation,
                SearchTenantSpace.pending_space_id.is_not(None),
            )
            .values(
                space_id=SearchTenantSpace.pending_space_id,
                pending_space_id=None,
                generation=SearchTenantSpace.generation + 1,
                updated_at=func.now(),
            )
        ),
    )
    return result.rowcount == 1


def language_mix(db: Session, organization_id: int | None) -> list[tuple[str | None, int]]:
    """``(language, files)`` of one tenant, most files first: what the model picker shows.

    Counts every file of the tenant, trashed ones included: a move re-embeds their documents
    too. Index: ``ix_media_file_organization_id``; ``None`` (the personal scope) is the same
    index read for NULL.
    """
    tenant = (
        MediaFile.organization_id == organization_id
        if organization_id is not None
        else MediaFile.organization_id.is_(None)
    )
    rows = db.execute(
        select(MediaFile.language, func.count(MediaFile.id))
        .where(tenant)
        .group_by(MediaFile.language)
        .order_by(func.count(MediaFile.id).desc(), MediaFile.language)
    )
    return [(language, int(files)) for language, files in rows]


def allowed_models(db: Session) -> list[str] | None:
    """The platform allow-list, or ``None`` when no platform admin has set one.

    Index: the unique ``system_settings.key``.
    """
    raw = db.execute(
        select(SystemSettings.value).where(SystemSettings.key == ALLOWED_MODELS_KEY)
    ).scalar_one_or_none()
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return [str(m) for m in value] if isinstance(value, list) else None


def set_allowed_models(db: Session, models: list[str]) -> None:
    """Store the platform allow-list (the caller validated every name against the catalog)."""
    row = db.execute(
        select(SystemSettings).where(SystemSettings.key == ALLOWED_MODELS_KEY)
    ).scalar_one_or_none()
    payload = json.dumps(sorted(set(models)))
    if row is None:
        db.add(
            SystemSettings(
                key=ALLOWED_MODELS_KEY,
                value=payload,
                description="Embedding models organization admins may choose from",
            )
        )
    else:
        row.value = payload
    db.flush()
