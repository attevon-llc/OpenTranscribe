"""Run a revision's ``upgrade()`` / ``downgrade()`` for real against a test connection."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

from sqlalchemy.engine import Connection


@contextlib.contextmanager
def alembic_operations(conn: Connection) -> Iterator[None]:
    """Bind alembic's ``op`` proxy to this test's connection, so ``upgrade()`` really runs.

    ``Operations.context()`` has no ``try``/``finally`` around its yield: a migration that
    raised would leave the proxy installed, pointing at a connection this test is about to
    close, for every later test on this xdist worker.
    """
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    cm = Operations.context(MigrationContext.configure(connection=conn))
    cm.__enter__()
    try:
        yield
    finally:
        cm.__exit__(None, None, None)
