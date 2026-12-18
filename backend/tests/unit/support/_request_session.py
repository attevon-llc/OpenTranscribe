"""Stand-ins for the tests that prove a helper uses the session its caller handed it.

Production code reads through ``session_or_own(db)`` (``app.db.session_utils``): a request hands
over its ``get_db`` session as ``db=``, a worker or script passes ``None`` and the helper opens a
short session of its own with ``SessionLocal()`` and closes it. A test picks ONE of these, by what
it wants to prove:

* the helper uses the session it was given: pass ``db=`` (a ``db_returning(rows)`` mock, or the
  real ``db_session``) and call ``forbid_private_sessions`` so a second session is an error;
* the helper opens a session of its own and the test's rows are in the savepoint-bound
  ``db_session``: call ``bridge_own_session(monkeypatch, db_session)``. Do NOT patch
  ``session_scope`` for this: production no longer opens its read sessions through it.

``forbid_private_sessions`` makes every way of opening a second session an error;
``db_returning`` is a session whose queries return the given rows; ``bridge_own_session`` makes
the own-session path of ``session_or_own`` hand out the test's session.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.db import base
from app.db import session_utils


def forbid_private_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("a helper opened a session of its own inside the request")

    for module in (base, session_utils):
        monkeypatch.setattr(module, "SessionLocal", refuse)
    monkeypatch.setattr(session_utils, "session_scope", refuse)


def db_returning(rows: list[Any]) -> MagicMock:
    """A ``Session`` whose statements yield ``rows``.

    Both styles a ``*_queries`` module uses answer: the legacy ``query(...).filter(...)``
    chain and ``execute(select(...))`` give ``rows``; ``scalar(select(...))`` gives the first row; ``scalars(select(...))`` gives each
    row's first column.
    """
    db = MagicMock(spec=Session)
    query = db.query.return_value
    query.filter.return_value = query
    query.distinct.return_value = query
    query.all.return_value = rows
    query.first.return_value = rows[0] if rows else None
    db.scalar.return_value = (
        (rows[0][0] if isinstance(rows[0], tuple) else rows[0]) if rows else None
    )
    db.execute.return_value.all.return_value = rows
    db.execute.return_value.first.return_value = rows[0] if rows else None
    db.scalars.side_effect = lambda *_a, **_k: iter(
        [row[0] if isinstance(row, tuple) else row for row in rows]
    )
    return db


def bridge_own_session(monkeypatch: pytest.MonkeyPatch, session: Session) -> Session:
    """Make ``session_or_own(None)`` yield ``session`` (the test's savepoint-bound ``db_session``).

    The rows a test creates live in an uncommitted savepoint, which a session opened by the
    helper itself cannot see. ``close`` is silenced because ``session_or_own`` closes what it
    opened, and that would end the test's own transaction; ``monkeypatch`` restores both.
    """
    monkeypatch.setattr(session_utils, "SessionLocal", lambda: session)
    monkeypatch.setattr(session, "close", lambda: None)
    return session
