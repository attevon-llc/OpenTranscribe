"""Fakes for the scale-dataset snapshot unit tests: an admin engine and an OpenSearch client."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one(self) -> Any:
        return self._value

    def first(self) -> Any:
        return self._value


class FakeAdmin:
    """Stands in for the maintenance-database engine; records every statement it is asked to run."""

    def __init__(self, sessions: int, snapshot_exists: bool = True) -> None:
        self.sessions, self.snapshot_exists = sessions, snapshot_exists
        self.statements: list[str] = []
        self.disposed = False

    @contextmanager
    def connect(self) -> Iterator[FakeAdmin]:
        yield self

    def execute(self, clause: Any, params: dict[str, str] | None = None) -> _Result:
        sql = str(clause)
        self.statements.append(sql)
        if "count(*)" in sql:
            return _Result(self.sessions)
        if "pg_database" in sql:
            return _Result((1,) if self.snapshot_exists else None)
        return _Result(None)

    def dispose(self) -> None:
        self.disposed = True


class FakeOpenSearch:
    """Records the calls that would change the cluster; reads return one snapshotted index."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.indices = self
        self.snapshot = self

    def delete(self, **kw: Any) -> None:
        self.calls.append("indices.delete")

    def create_repository(self, **kw: Any) -> None:
        self.calls.append("create_repository")

    def get(self, **kw: Any) -> dict[str, Any]:
        return {"snapshots": [{"indices": ["chunks_a"]}]}

    def restore(self, **kw: Any) -> dict[str, Any]:
        self.calls.append("snapshot.restore")
        return {}
