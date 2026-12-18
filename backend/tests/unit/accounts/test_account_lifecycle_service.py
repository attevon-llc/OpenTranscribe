"""FedRAMP AC-2 account-inactivity expiration sweep (#567 item 3).

Drives the real ``run_inactivity_sweep`` against a real Postgres session
(``db_session``) — never a fake DB — since the function's correctness rests
entirely on real filter/count queries (NULL exclusion, the super-admin
protection count) that a hand-mocked query object cannot faithfully exercise.

⚠️ The one test that exercises the sweep's **rollback** path uses
``production_txn_session`` instead, because ``db_session``'s commit and rollback are
asymmetric in a way no application code can be written around. That fixture's
docstring is the full explanation; read it before moving a test between the two.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.auth.audit_events import AuditEventType
from app.core.config import settings
from app.core.role_names import ROLE_SUPER_ADMIN
from app.models.user import User
from app.services.accounts import account_lifecycle_service
from app.services.accounts.account_lifecycle_service import run_inactivity_sweep

# Shares a worker with test_last_super_admin_guard.py, whose concurrency test commits
# active super_admins that this module's "lone super_admin" tests must not see.
pytestmark = pytest.mark.xdist_group("last_super_admin")


def _user(db_session, *, last_login_at, role="user", is_active=True):
    unique_id = str(uuid.uuid4())[:8]
    user = User(
        email=f"inactivity_{unique_id}@example.com",
        full_name="Inactivity Sweep Test User",
        hashed_password="not-a-real-hash",
        is_active=is_active,
        is_superuser=(role == "super_admin"),
        role=role,
        last_login_at=last_login_at,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture(autouse=True)
def _no_other_account_is_idle(request):
    """The sweep scans the whole ``user`` table, so every account a shared database already
    holds counts as a candidate. A development database keeps accounts from old test runs whose
    last login aged past 90 days (a calendar time bomb: the same assertions read 0-2 until the
    day they read 7-9). Give every existing account a login of right now, inside the test's own
    rolled-back transaction, so each assertion counts only the rows this test creates."""
    uses_production_txn = "production_txn_session" in request.fixturenames
    db = request.getfixturevalue("production_txn_session" if uses_production_txn else "db_session")
    db.execute(text('UPDATE "user" SET last_login_at = now() WHERE last_login_at IS NOT NULL'))
    db.commit()


@pytest.fixture
def expiration_enabled(monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNT_EXPIRATION_ENABLED", True)
    monkeypatch.setattr(settings, "ACCOUNT_INACTIVE_DAYS", 90)


@pytest.fixture
def audit_events(monkeypatch):
    """Spy on every audit_logger.log call, real object mutation aside."""
    events = []
    monkeypatch.setattr(
        account_lifecycle_service.audit_logger,
        "log",
        lambda **kwargs: events.append(kwargs),
    )
    return events


def test_disabled_by_default_touches_nothing(db_session, monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNT_EXPIRATION_ENABLED", False)
    user = _user(db_session, last_login_at=datetime.now(UTC) - timedelta(days=999))

    result = run_inactivity_sweep(db_session)

    assert result == {"status": "disabled", "reason": "not_enabled"}
    db_session.refresh(user)
    assert user.is_active is True


def test_a_user_past_the_threshold_is_deactivated(db_session, expiration_enabled, audit_events):
    stale_login = datetime.now(UTC) - timedelta(days=91)
    user = _user(db_session, last_login_at=stale_login)

    result = run_inactivity_sweep(db_session)

    assert result["deactivated"] == 1
    assert result["candidates_checked"] == 1
    assert result["errors"] == 0
    db_session.refresh(user)
    assert user.is_active is False

    # revoke_all_sessions emits its own AUTH_TOKEN_REVOKE event independently
    # (even with zero real sessions to revoke) — filter to the one this module
    # itself is responsible for.
    expiry_events = [
        e for e in audit_events if e["event_type"] == AuditEventType.AUTH_ACCOUNT_EXPIRED
    ]
    assert len(expiry_events) == 1
    event = expiry_events[0]
    assert event["user_id"] is None, "the sweep has no human actor"
    assert event["target_user_id"] == user.id
    assert event["target_username"] == user.email
    assert event["details"]["trigger"] == "inactivity"
    assert event["details"]["inactive_days_threshold"] == 90


def test_a_user_just_under_the_threshold_stays_active(db_session, expiration_enabled):
    recent_login = datetime.now(UTC) - timedelta(days=89)
    user = _user(db_session, last_login_at=recent_login)

    result = run_inactivity_sweep(db_session)

    assert result["deactivated"] == 0
    assert result["candidates_checked"] == 0
    db_session.refresh(user)
    assert user.is_active is True


def test_null_last_login_at_is_never_treated_as_inactive(db_session, expiration_enabled):
    """NULL means 'never recorded a login', not 'infinitely idle' — see
    models/CLAUDE.md's note on this exact column. An account that has never
    authenticated has nothing to expire.
    """
    user = _user(db_session, last_login_at=None)

    result = run_inactivity_sweep(db_session)

    assert result["deactivated"] == 0
    assert result["candidates_checked"] == 0
    db_session.refresh(user)
    assert user.is_active is True


def test_an_already_inactive_user_is_not_a_candidate(db_session, expiration_enabled):
    stale_login = datetime.now(UTC) - timedelta(days=999)
    user = _user(db_session, last_login_at=stale_login, is_active=False)

    result = run_inactivity_sweep(db_session)

    assert result["candidates_checked"] == 0
    db_session.refresh(user)
    assert user.is_active is False


def _neutralize_other_super_admins(db_session, keep: User) -> None:
    """Demote every OTHER active super_admin in the test DB (e.g. the seeded
    bootstrap account) so a "last super_admin" test controls its own invariant
    instead of silently depending on how many happen to pre-exist — the same
    technique test_last_super_admin_guard.py's TestTheGuardItself uses.
    """
    for other in (
        db_session.query(User)
        .filter(User.role == ROLE_SUPER_ADMIN, User.id != keep.id, User.is_active.is_(True))
        .all()
    ):
        other.role = "user"
        other.is_superuser = False
    db_session.commit()


def test_the_last_active_super_admin_is_skipped_not_deactivated(
    db_session, expiration_enabled, audit_events
):
    stale_login = datetime.now(UTC) - timedelta(days=999)
    lone_super_admin = _user(db_session, last_login_at=stale_login, role="super_admin")
    _neutralize_other_super_admins(db_session, keep=lone_super_admin)

    result = run_inactivity_sweep(db_session)

    assert result["skipped_super_admin"] == 1
    assert result["deactivated"] == 0
    db_session.refresh(lone_super_admin)
    assert lone_super_admin.is_active is True

    # The skip itself must be audited (F4) -- a FedRAMP control declining to apply
    # to a privileged account belongs in the trail, not just a worker log line.
    assert len(audit_events) == 1
    event = audit_events[0]
    # A distinct event type from an actual deactivation (AUTH_ACCOUNT_EXPIRED) --
    # an assessor must not need to string-match `details.trigger` to tell an
    # exemption apart from a real expiry.
    assert event["event_type"] == AuditEventType.AUTH_ACCOUNT_EXPIRATION_SKIPPED
    assert event["event_type"] != AuditEventType.AUTH_ACCOUNT_EXPIRED
    assert event["user_id"] is None, "the sweep has no human actor"
    assert event["target_user_id"] == lone_super_admin.id
    assert event["details"]["trigger"] == "inactivity_skipped_super_admin"


def test_two_eligible_super_admins_in_one_sweep_deactivates_at_most_one(
    db_session, expiration_enabled
):
    """TOCTOU regression: the super_admin guard used to be computed ONCE from a
    pre-loop snapshot. With two inactivity-eligible super_admins in the same
    sweep, that snapshot saw both as "not the last one" (each excluded the other
    from its own count) and would deactivate both -- leaving the deployment with
    zero active super_admins. The guard must be re-checked per candidate against
    CURRENT state, accounting for anyone the sweep has already deactivated
    earlier in the same pass.
    """
    stale_login = datetime.now(UTC) - timedelta(days=999)
    first = _user(db_session, last_login_at=stale_login, role="super_admin")
    # Neutralize any other pre-existing (e.g. seeded bootstrap) super_admins BEFORE
    # creating `second` -- `_neutralize_other_super_admins` demotes every active
    # super_admin except the one it's told to keep, and `second` must survive it.
    _neutralize_other_super_admins(db_session, keep=first)
    second = _user(db_session, last_login_at=stale_login, role="super_admin")

    result = run_inactivity_sweep(db_session)

    assert result["deactivated"] <= 1
    assert result["deactivated"] + result["skipped_super_admin"] == 2

    db_session.refresh(first)
    db_session.refresh(second)
    active_count = sum(1 for u in (first, second) if u.is_active)
    assert active_count == 1, "at least one super_admin must remain active"


def test_the_sweep_decides_through_the_shared_locking_count(
    db_session, expiration_enabled, monkeypatch
):
    """The sweep's last-super_admin check must be the guard's own locking count.

    An unlocked count of its own let the sweep and a concurrent admin demotion each
    count the other's target as a survivor. ``count_other_active_super_admins`` locks
    every active super_admin row (pinned with two real sessions in
    ``test_last_super_admin_guard.py::TestConcurrentGuardsSerialize``); this pins that
    the sweep goes through it, with the accounts it already disabled excluded.
    """
    from app.services.accounts import account_security_service

    calls: list[tuple[int, frozenset[int]]] = []
    real = account_security_service.count_other_active_super_admins

    def _spy(db, user, *, already_removed=frozenset()):
        calls.append((int(user.id), frozenset(already_removed)))
        return real(db, user, already_removed=already_removed)

    monkeypatch.setattr(
        account_lifecycle_service, "count_other_active_super_admins", _spy, raising=False
    )
    stale_login = datetime.now(UTC) - timedelta(days=999)
    lone_super_admin = _user(db_session, last_login_at=stale_login, role="super_admin")
    _neutralize_other_super_admins(db_session, keep=lone_super_admin)

    result = run_inactivity_sweep(db_session)

    assert calls == [(int(lone_super_admin.id), frozenset())]
    assert result["skipped_super_admin"] == 1


def test_exempted_super_admin_audit_row_has_no_expiry_event_for_that_run(
    db_session, expiration_enabled, audit_events
):
    """The exempted super_admin's audit row must carry the distinct SKIPPED event
    type, and no AUTH_ACCOUNT_EXPIRED row for that same user/run -- otherwise the
    only way to tell an exemption from a real deactivation is string-matching
    `details.trigger`, which is exactly what issue asked to stop doing.
    """
    stale_login = datetime.now(UTC) - timedelta(days=999)
    lone_super_admin = _user(db_session, last_login_at=stale_login, role="super_admin")
    _neutralize_other_super_admins(db_session, keep=lone_super_admin)

    result = run_inactivity_sweep(db_session)

    assert result["skipped_super_admin"] == 1
    db_session.refresh(lone_super_admin)
    assert lone_super_admin.is_active is True

    events_for_user = [e for e in audit_events if e["target_user_id"] == lone_super_admin.id]
    assert len(events_for_user) == 1
    assert events_for_user[0]["event_type"] == AuditEventType.AUTH_ACCOUNT_EXPIRATION_SKIPPED

    expired_rows_for_user = [
        e
        for e in audit_events
        if e["target_user_id"] == lone_super_admin.id
        and e["event_type"] == AuditEventType.AUTH_ACCOUNT_EXPIRED
    ]
    assert expired_rows_for_user == []


def test_an_inactive_super_admin_is_deactivated_when_another_stays_active(
    db_session, expiration_enabled
):
    stale_login = datetime.now(UTC) - timedelta(days=999)
    inactive_admin = _user(db_session, last_login_at=stale_login, role="super_admin")
    # A second, currently-active super_admin — deactivating the first one does
    # not zero out the deployment's admin capability, so it's not protected.
    _user(db_session, last_login_at=datetime.now(UTC), role="super_admin")

    result = run_inactivity_sweep(db_session)

    assert result["deactivated"] == 1
    assert result["skipped_super_admin"] == 0
    db_session.refresh(inactive_admin)
    assert inactive_admin.is_active is False


def test_one_bad_row_does_not_abort_the_whole_sweep(
    production_txn_session, expiration_enabled, monkeypatch
):
    """A failure on one candidate must cost that candidate only.

    Uses ``production_txn_session`` rather than ``db_session`` — see that fixture's
    docstring: under the shared fixture the sweep's ``db.rollback()`` rolls back the
    whole test transaction, so the second candidate's row no longer exists to process
    and the invariant is untestable rather than broken.
    """
    db = production_txn_session
    stale_login = datetime.now(UTC) - timedelta(days=999)
    # Captured as plain ints, not held as ORM objects: a rollback expires every object
    # the session is tracking, so a by-id query is the trustworthy way to read real
    # post-sweep DB state.
    first_id = _user(db, last_login_at=stale_login).id
    second_id = _user(db, last_login_at=stale_login).id

    real_disable = account_lifecycle_service._disable_inactive_user
    failed_ids: list[int] = []

    def flaky_disable(session, user, *, last_login_at):
        if not failed_ids:
            # Whichever candidate the sweep reaches FIRST is the one that fails. The
            # candidate query has no ORDER BY, and pinning the failure to a specific id
            # would let a "stop the batch on the first error" regression pass whenever
            # the healthy row happened to be visited first.
            failed_ids.append(int(user.id))
            # Dirty the session (matches a genuine mid-commit failure) before raising,
            # rather than raising before any DB work happens at all — that's the shape
            # a real failure in here actually takes.
            user.is_active = False
            session.flush()
            raise RuntimeError("simulated failure disabling this one row")
        return real_disable(session, user, last_login_at=last_login_at)

    monkeypatch.setattr(account_lifecycle_service, "_disable_inactive_user", flaky_disable)

    result = run_inactivity_sweep(db)

    # Both rows really were candidates: without this the counts below could be
    # satisfied by ambient stale accounts instead of the two created here.
    assert result["candidates_checked"] == 2
    assert result["errors"] == 1
    assert result["deactivated"] == 1
    assert len(failed_ids) == 1, "exactly one candidate should have been made to fail"

    failed_id = failed_ids[0]
    survivor_id = second_id if failed_id == first_id else first_id
    states = dict(
        db.query(User.id, User.is_active).filter(User.id.in_([first_id, second_id])).all()
    )
    assert set(states) == {first_id, second_id}, "the sweep must not lose either row"
    assert states[survivor_id] is False, (
        "the candidate visited after the failure was skipped — one bad row aborted the batch"
    )
    assert states[failed_id] is True, "the failed candidate's partial write survived the rollback"
