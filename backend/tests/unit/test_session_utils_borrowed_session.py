"""``session_or_own`` and ``get_refreshed_object``: a request's session is never replaced.

A helper shared by requests and workers borrows the caller's session when it is given one, and
opens (and closes) its own only for a worker that passes none.
"""

from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from app.db import base
from app.db import session_utils
from app.db.session_utils import get_refreshed_object
from app.db.session_utils import session_or_own


def test_a_borrowed_session_is_yielded_untouched(monkeypatch):
    monkeypatch.setattr(
        base, "SessionLocal", lambda: pytest.fail("opened a session despite being given one")
    )
    monkeypatch.setattr(session_utils, "SessionLocal", base.SessionLocal)
    borrowed = MagicMock()

    with session_or_own(borrowed) as session:
        assert session is borrowed

    assert borrowed.method_calls == []


def test_an_own_session_is_closed_and_never_committed(monkeypatch):
    own = MagicMock()
    monkeypatch.setattr(session_utils, "SessionLocal", lambda: own)

    with session_or_own(None) as session:
        assert session is own

    own.close.assert_called_once_with()
    own.commit.assert_not_called()


def test_an_own_session_is_closed_when_the_body_raises(monkeypatch):
    own = MagicMock()
    monkeypatch.setattr(session_utils, "SessionLocal", lambda: own)

    with pytest.raises(RuntimeError), session_or_own(None):
        raise RuntimeError("boom")

    own.close.assert_called_once_with()


def test_get_refreshed_object_does_not_retry_on_a_second_session(monkeypatch):
    monkeypatch.setattr(
        session_utils, "SessionLocal", lambda: pytest.fail("opened a second session")
    )
    db = MagicMock()
    db.query.side_effect = OperationalError("SELECT 1", {}, Exception("connection lost"))

    with pytest.raises(OperationalError):
        get_refreshed_object(db, MagicMock(), 7)
