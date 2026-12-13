"""Stand-ins for the tests that prove a helper uses the session its caller handed it.

``forbid_private_sessions`` makes every way of opening a second session an error; ``db_returning``
is a session whose queries return the given rows.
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
    """A ``Session`` whose ``query(...).filter(...)...`` chain yields ``rows``."""
    db = MagicMock(spec=Session)
    query = db.query.return_value
    query.filter.return_value = query
    query.distinct.return_value = query
    query.all.return_value = rows
    query.first.return_value = rows[0] if rows else None
    return db
