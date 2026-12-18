"""Repository reads behind the platform admin's embedding-space overview (#978 SM-E).

All of its SQL. Each function takes the caller's session and never commits; every query names
its index (``tests/unit/search/test_space_query_plans.py`` reads the plans).
"""

from __future__ import annotations

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.search_embedding_space import SearchEmbeddingSpace
from app.models.search_embedding_space import SearchTenantSpace


def recent_spaces(db: Session, limit: int) -> list[SearchEmbeddingSpace]:
    """The newest ``limit`` spaces of every state. Index: the primary key, scanned backwards."""
    return list(
        db.execute(
            select(SearchEmbeddingSpace).order_by(SearchEmbeddingSpace.id.desc()).limit(limit)
        ).scalars()
    )


def tenant_counts(db: Session) -> dict[int, int]:
    """``space_id -> tenants`` whose current space it is (one row per space in use).

    Index: ``ix_search_tenant_space_space``.
    """
    rows = db.execute(
        select(SearchTenantSpace.space_id, func.count(SearchTenantSpace.id)).group_by(
            SearchTenantSpace.space_id
        )
    )
    return {int(space_id): int(count) for space_id, count in rows}
