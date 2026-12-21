"""A due self-service erasure may not remove the last active super administrator (#1354).

The request-time check alone is not enough: two super administrators can both request while each
sees the other, and the other can be demoted or deactivated during the grace period. The check is
repeated when the request is executed.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.core.constants.privacy import GDPR_SELF_ERASURE_ENABLED_KEY
from app.core.constants.privacy import GDPR_SELF_ERASURE_GRACE_DAYS_KEY
from app.core.security import get_password_hash
from app.models.erasure import ErasureLedgerEntry
from app.models.user import User
from app.services.privacy import ledger_queries
from app.services.privacy import scheduled_erasure_service as executor
from app.services.privacy import self_erasure_service as service
from app.services.system.system_settings_service import set_setting

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
DUE = NOW + timedelta(days=30)


@pytest.fixture(autouse=True)
def journal_dir(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def enabled(db_session):
    set_setting(db_session, GDPR_SELF_ERASURE_ENABLED_KEY, True)
    set_setting(db_session, GDPR_SELF_ERASURE_GRACE_DAYS_KEY, 14)


@pytest.fixture(autouse=True)
def only_this_super_admin(db_session, super_admin_user):
    """Make ``super_admin_user`` the only active super administrator the rule can see.

    A database that already holds one (the dev stack's seeded admin) would otherwise count as
    "another active super administrator" and make every blocked-case assertion false. The
    update lives in the test's own transaction and is rolled back with it; the rule and its
    guard are untouched.
    """
    db_session.query(User).filter(
        User.role == "super_admin", User.id != super_admin_user.id
    ).update({User.is_active: False}, synchronize_session="fetch")
    db_session.commit()


@pytest.fixture
def erased(monkeypatch) -> list[int]:
    """Stand-in for the destroy: records the call and leaves the user row in place, which is
    exactly what an erasure that is still running looks like to a concurrent one."""
    calls: list[int] = []

    def fake_erase_user(db, user_id, **kwargs):
        calls.append(int(user_id))
        return {}

    monkeypatch.setattr("app.services.privacy.gdpr_erasure_service.erase_user", fake_erase_user)
    return calls


@pytest.fixture
def audit_actions(monkeypatch) -> list[str]:
    actions: list[str] = []
    monkeypatch.setattr(
        "app.services.privacy.ledger.audit_logger.log",
        lambda **kw: (
            actions.append(kw["details"]["action"])
            if kw["details"]["action"] == "gdpr_self_erasure_blocked"
            else None
        ),
    )
    return actions


def _super_admin(db) -> User:
    user = User(
        email=f"sa_{uuid_pkg.uuid4().hex[:8]}@example.com",
        full_name="SA",
        hashed_password=get_password_hash("x"),
        is_active=True,
        is_superuser=True,
        role="super_admin",
    )
    db.add(user)
    db.commit()
    return user


def _entry(db, user) -> ErasureLedgerEntry:
    return service.request_self_erasure(db, user, now=NOW)


def test_two_due_super_admins_erase_exactly_one(
    db_session, super_admin_user, erased, audit_actions
):
    other = _super_admin(db_session)
    first, second = _entry(db_session, super_admin_user), _entry(db_session, other)

    ran = [executor._execute_one(db_session, int(e.id), DUE) for e in (first, second)]
    db_session.expire_all()

    assert erased == [super_admin_user.id]
    assert ran == [True, False]
    assert db_session.get(ErasureLedgerEntry, first.id).status == "pending"
    blocked = db_session.get(ErasureLedgerEntry, second.id)
    assert (blocked.status, blocked.deferred_reason) == ("cancelled", None)
    assert audit_actions == ["gdpr_self_erasure_blocked"]


@pytest.mark.parametrize("change", ["deactivated", "demoted"])
def test_super_admin_left_alone_after_the_other_goes_is_not_erased(
    db_session, super_admin_user, erased, audit_actions, change
):
    other = _super_admin(db_session)
    entry = _entry(db_session, super_admin_user)
    if change == "deactivated":
        other.is_active = False
    else:
        other.role = "admin"
        other.is_superuser = False
    db_session.commit()

    assert executor._execute_one(db_session, int(entry.id), DUE) is False
    db_session.expire_all()

    assert erased == []
    assert db_session.get(ErasureLedgerEntry, entry.id).status == "cancelled"
    assert db_session.get(User, super_admin_user.id) is not None
    assert audit_actions == ["gdpr_self_erasure_blocked"]


def test_a_super_admin_with_another_active_one_is_erased(
    db_session, super_admin_user, erased, audit_actions
):
    _super_admin(db_session)
    entry = _entry(db_session, super_admin_user)

    assert executor._execute_one(db_session, int(entry.id), DUE) is True

    assert erased == [super_admin_user.id]
    assert audit_actions == []


def test_a_non_admin_is_unaffected(db_session, normal_user, erased):
    entry = _entry(db_session, normal_user)

    assert executor._execute_one(db_session, int(entry.id), DUE) is True

    assert erased == [normal_user.id]
    assert db_session.get(ErasureLedgerEntry, entry.id).status == "pending"


def test_a_blocked_request_is_not_picked_up_again(db_session, super_admin_user, erased):
    other = _super_admin(db_session)
    entry = _entry(db_session, super_admin_user)
    other.is_active = False
    db_session.commit()
    executor._execute_one(db_session, int(entry.id), DUE)

    assert ledger_queries.due_grace_entries(db_session, limit=10, now=DUE) == []
    assert executor._execute_one(db_session, int(entry.id), DUE) is False
    assert erased == []


def test_a_blocked_request_is_what_get_last_blocked_request_reports(
    db_session, super_admin_user, erased
):
    other = _super_admin(db_session)
    entry = _entry(db_session, super_admin_user)
    other.is_active = False
    db_session.commit()
    executor._execute_one(db_session, int(entry.id), DUE)
    db_session.expire_all()

    blocked = service.get_last_blocked_request(db_session, int(super_admin_user.id))

    assert blocked is not None
    assert blocked.id == entry.id
    # The subject's own cancellation stamps cancelled_at; a block does not, which is what tells
    # the two apart.
    assert blocked.cancelled_at is None
    assert service.get_open_request(db_session, int(super_admin_user.id)) is None


def test_a_retry_after_a_hold_releases_does_not_erase_the_last_super_admin(
    db_session, super_admin_user, erased, audit_actions
):
    """The check ran when the request first executed; a hold deferred it, and by the time the
    hold lifts and the sweep retries (``run_entry``), the other super administrator is gone."""
    other = _super_admin(db_session)
    entry = _entry(db_session, super_admin_user)
    assert executor._execute_one(db_session, int(entry.id), DUE) is True
    # What erase_user leaves when a held file kept the account: a legal-hold deferral.
    entry.status, entry.deferred_reason = "deferred", "legal_hold"
    other.role, other.is_superuser = "admin", False
    db_session.commit()

    summary = executor.run_entry(db_session, entry)
    db_session.expire_all()

    assert erased == [super_admin_user.id], "only the first execution reached the destroy"
    assert summary["complete"] is False
    assert db_session.get(ErasureLedgerEntry, entry.id).status == "cancelled"
    assert audit_actions == ["gdpr_self_erasure_blocked"]


def test_a_due_entry_is_started_by_the_ledger_state_machine(db_session, normal_user, erased):
    """The executor's ``deferred -> pending`` move is ``ledger.start_scheduled_run`` (D-007)."""
    from unittest.mock import patch

    from app.services.privacy import ledger

    entry = _entry(db_session, normal_user)
    with patch.object(ledger, "start_scheduled_run", wraps=ledger.start_scheduled_run) as start:
        assert executor._execute_one(db_session, int(entry.id), DUE) is True

    assert [c.args[0].id for c in start.call_args_list] == [entry.id]
    assert erased == [normal_user.id]
