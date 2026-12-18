"""Per-item isolation in the auth services must not turn a busy database into a quiet result.

A pool timeout or an ``OperationalError`` is a property of the database, not of one account, one
user or one mail lookup. Swallowing it reported "failed" per account (directory sync), enforced
nothing and said so per user (session cap), or sent mail from the wrong transport (designated
mail config). Each now propagates it, and ordinary errors keep their isolation.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError

from app.auth.ldap_probe import LdapProbe
from app.core.db_overload import PoolTimeoutError
from app.models.user import User
from app.services.auth import directory_sync_service as dss
from app.services.auth import email_service
from app.services.auth import session_cap_service as scs

pytestmark = pytest.mark.unit


def _overload() -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception("server closed the connection"))


def test_directory_reconcile_propagates_an_overload_and_isolates_other_errors(monkeypatch):
    user = User(uuid=uuid4(), email="a@example.test")
    probe = LdapProbe(status="present")
    db = MagicMock()

    monkeypatch.setattr(dss, "reconcile_user", MagicMock(side_effect=_overload()))
    with pytest.raises(OperationalError):
        dss._reconcile(db, user, probe, dry_run=False)

    monkeypatch.setattr(dss, "reconcile_user", MagicMock(side_effect=ValueError("bad mapping")))
    entry = dss._reconcile(db, user, probe, dry_run=False)
    assert entry is not None
    assert entry["error"] == "Reconciliation failed (ValueError)"


def test_designated_mail_config_propagates_an_overload_and_degrades_on_other_errors(monkeypatch):
    def _fails_with(exc: Exception):
        monkeypatch.setattr(email_service, "load_auth_mail_config", MagicMock(side_effect=exc))
        return email_service.EmailService(session_factory=MagicMock())

    with pytest.raises(PoolTimeoutError):
        _fails_with(PoolTimeoutError())._designated_config()
    assert _fails_with(RuntimeError("bad row"))._designated_config() is None


def test_session_cap_sweep_propagates_an_overload_and_isolates_other_errors(monkeypatch):
    db = MagicMock()
    db.execute.return_value.fetchall.return_value = [
        SimpleNamespace(user_id=1, active_count=9),
        SimpleNamespace(user_id=2, active_count=9),
    ]
    monkeypatch.setattr(
        scs, "get_auth_settings", lambda _db: SimpleNamespace(max_concurrent_sessions=3)
    )

    monkeypatch.setattr(scs, "enforce_session_ceiling", MagicMock(side_effect=_overload()))
    with pytest.raises(OperationalError):
        scs.run_session_cap_sweep(db)
    db.rollback.assert_called()

    enforce = MagicMock(side_effect=[ValueError("bad row"), []])
    monkeypatch.setattr(scs, "enforce_session_ceiling", enforce)
    report = scs.run_session_cap_sweep(db)
    assert enforce.call_count == 2
    assert report["sessions_revoked"] == 0
