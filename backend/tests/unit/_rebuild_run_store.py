"""An in-memory twin of ``chunk_rebuild_run.PostgresRunStore`` for unit tests.

It enforces the one thing the table enforces that the code relies on: at most one run in an
active state (``uq_search_index_run_one_active``). The real store is exercised against Postgres
by ``test_search_index_run_store.py`` and ``test_search_index_run_query_plans.py`` (wave run).
"""

from __future__ import annotations

import copy

from app.services.search.chunk_rebuild_run import ACTIVE_STATES
from app.services.search.chunk_rebuild_run import RebuildRun


class MemoryRunStore:
    def __init__(self) -> None:
        self.rows: dict[str, RebuildRun] = {}

    def insert(self, run: RebuildRun) -> bool:
        if run.state in ACTIVE_STATES and self.active() is not None:
            return False
        self.rows[run.run_id] = copy.deepcopy(run)
        return True

    def get(self, run_id: str) -> RebuildRun | None:
        row = self.rows.get(run_id)
        return copy.deepcopy(row) if row else None

    def active(self) -> RebuildRun | None:
        found = [r for r in self.rows.values() if r.state in ACTIVE_STATES]
        return copy.deepcopy(found[0]) if found else None

    def recent(self, limit: int) -> list[RebuildRun]:
        rows = sorted(self.rows.values(), key=lambda r: r.started_at, reverse=True)
        return [copy.deepcopy(r) for r in rows[:limit]]

    def update(self, run: RebuildRun) -> None:
        self.rows[run.run_id] = copy.deepcopy(run)
