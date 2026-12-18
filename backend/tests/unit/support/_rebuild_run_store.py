"""An in-memory twin of ``chunk_rebuild_run.PostgresRunStore`` for unit tests.

It enforces the one thing the table enforces that the code relies on: at most one run holding
the slot (``uq_search_index_run_one_active``; a tenant move in its window does not hold it). The real store is exercised against Postgres
by ``test_search_index_run_store.py`` and ``test_search_index_run_query_plans.py`` (wave run).
"""

from __future__ import annotations

import copy

from sqlalchemy.exc import IntegrityError

from app.services.search.chunk_rebuild_run import ACTIVE_STATES
from app.services.search.chunk_rebuild_run import RUN_KIND_TENANT_MOVE
from app.services.search.chunk_rebuild_run import RebuildRun
from app.services.search.chunk_rebuild_run import RebuildState


def holds_slot(state: str, kind: str) -> bool:
    """``ACTIVE_STATES_SQL`` in Python: which runs exclude every other run.

    A tenant move inside its rollback window is per tenant and leaves the slot free (v477); a
    rebuild or copy holds it through its window. The SQL itself is proved against Postgres by
    ``test_v477_migration_consistency.py``.
    """
    if state == RebuildState.SWAPPED.value:
        return kind != RUN_KIND_TENANT_MOVE
    return state in {s.value for s in ACTIVE_STATES}


class MemoryRunStore:
    def __init__(self) -> None:
        self.rows: dict[str, RebuildRun] = {}

    def insert(self, run: RebuildRun) -> bool:
        if holds_slot(run.state, run.kind) and self.active() is not None:
            return False
        self.rows[run.run_id] = copy.deepcopy(run)
        return True

    def get(self, run_id: str) -> RebuildRun | None:
        row = self.rows.get(run_id)
        return copy.deepcopy(row) if row else None

    def active(self, db: object = None) -> RebuildRun | None:
        found = [r for r in self.rows.values() if holds_slot(r.state, r.kind)]
        return copy.deepcopy(found[0]) if found else None

    def recent(self, limit: int, db: object = None) -> list[RebuildRun]:
        rows = sorted(self.rows.values(), key=lambda r: r.started_at, reverse=True)
        return [copy.deepcopy(r) for r in rows[:limit]]

    def update(self, run: RebuildRun) -> None:
        other = self.active()
        if holds_slot(run.state, run.kind) and other is not None and other.run_id != run.run_id:
            raise IntegrityError("UPDATE", {}, Exception("uq_search_index_run_one_active"))
        self.rows[run.run_id] = copy.deepcopy(run)
