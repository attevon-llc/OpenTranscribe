"""Issue #632: ``max_concurrent_sessions`` must be a real ceiling, not a target rate.

The old mechanism revoked exactly one session and minted exactly one on every login
above the cap — a conservation law once the active count already sits at or above
the limit, so it could never bring the count back down, and with no gap lock two
concurrent logins could both mint with no eviction at all, netting the count UP.
Five other minting paths (OIDC, SAML, PKI, proxy, MFA enrollment,
``account_security_service.reissue_current_session``) enforced nothing whatsoever.

The fix is a shared post-condition, ``session_ceiling.enforce_session_ceiling``: "keep
the newest N active sessions, revoke the rest" — expressed as one
``UPDATE ... WHERE id IN (SELECT ... newest_rank > :limit)`` statement, applied both at
login (``login.py``) and inside the universal choke point
(``token_service.create_refresh_token``, called by every minting path).

Everything here runs against a real Postgres ``db_session`` — the defect is a race
and a conservation-law argument about SQL semantics, not something a mock can stand
in for.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.auth.session_ceiling import enforce_session_ceiling
from app.auth.token_service import TokenService
from tests.fixtures.query_budget import count_statements
from tests.fixtures.refresh_token_rows import active_count
from tests.fixtures.refresh_token_rows import active_jtis
from tests.fixtures.refresh_token_rows import save_session_config
from tests.fixtures.refresh_token_rows import seed_session

pytestmark = pytest.mark.xdist_group("auth_config_behaviour")


# ── 1. the headline convergence test ──────────────────────────────────────────────


def test_login_converges_an_existing_backlog_to_the_cap(client, db_session, normal_user):
    """20 pre-existing active sessions + a cap of 5 must leave exactly 5 after login.

    This is RED against the pre-#632 mechanism: "revoke one, mint one" leaves 20
    active sessions before the call and 20 after (one of the original 20 gone, the
    freshly minted one added).
    """
    save_session_config(
        db_session,
        normal_user,
        max_concurrent_sessions=5,
        concurrent_session_policy="terminate_oldest",
    )
    for i in range(20):
        seed_session(db_session, normal_user, created_at=datetime.now(UTC) - timedelta(minutes=i))

    response = client.post(
        "/api/auth/token",
        data={"username": normal_user.email, "password": "password123"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 200, response.text

    assert active_count(db_session, normal_user) == 5


# ── 2. idempotent / absolute ───────────────────────────────────────────────────────


def test_enforce_session_ceiling_is_idempotent(db_session, normal_user):
    for _ in range(7):
        seed_session(db_session, normal_user)

    revoked_first = enforce_session_ceiling(db_session, normal_user.id, 5)
    db_session.commit()
    assert len(revoked_first) == 2
    assert active_count(db_session, normal_user) == 5

    revoked_second = enforce_session_ceiling(db_session, normal_user.id, 5)
    db_session.commit()
    assert revoked_second == []
    assert active_count(db_session, normal_user) == 5


# ── 3. the newest row is never the one evicted ─────────────────────────────────────


def test_the_newest_row_survives_identical_created_at(db_session, normal_user):
    """The real production case: rows minted in the same transaction tie on
    ``created_at`` (``server_default=func.now()``). Without the ``id DESC``
    tiebreaker, the row just inserted could be the one evicted.
    """
    same_instant = datetime.now(UTC)
    rows = [seed_session(db_session, normal_user, created_at=same_instant) for _ in range(5)]
    # ids are assigned in insertion order by the serial PK.
    newest = max(rows, key=lambda r: r.id)

    enforce_session_ceiling(db_session, normal_user.id, 1)
    db_session.commit()

    live = active_jtis(db_session, normal_user)
    assert live == {str(newest.jti)}, f"expected only the highest-id row to survive, got {live}"


# ── 4. batch bound ──────────────────────────────────────────────────────────────────


def test_batch_limit_bounds_a_single_call(db_session, normal_user):
    for _ in range(105):
        seed_session(db_session, normal_user)

    revoked_first = enforce_session_ceiling(db_session, normal_user.id, 5, batch_limit=50)
    db_session.commit()
    assert len(revoked_first) == 50
    assert active_count(db_session, normal_user) == 55

    revoked_second = enforce_session_ceiling(db_session, normal_user.id, 5, batch_limit=50)
    db_session.commit()
    assert len(revoked_second) == 50
    assert active_count(db_session, normal_user) == 5


def test_batched_eviction_revokes_each_surplus_session_exactly_once(db_session, normal_user):
    """25 active, keep 5, batches of 10: 10 + 10 + 0 revoked, never the same row twice.

    The rank filter replaced ``OFFSET``; this walks it the way the periodic sweep does and
    checks the survivors are the five newest and the cost does not grow with the backlog.
    """
    now = datetime.now(UTC)
    rows = [
        seed_session(db_session, normal_user, created_at=now - timedelta(minutes=i))
        for i in range(25)
    ]
    newest_five = {str(r.jti) for r in rows[:5]}
    # Read before counting: the seeding commits expired ``normal_user``, and reading its id
    # inside the block would count the ORM's reload of the user as a statement of the sweep.
    user_id = normal_user.id

    batches: list[list[str]] = []
    with count_statements(db_session.connection()) as big:
        batches.append(enforce_session_ceiling(db_session, user_id, 5, batch_limit=10))
    for _ in range(2):
        batches.append(enforce_session_ceiling(db_session, user_id, 5, batch_limit=10))
    db_session.commit()

    assert [len(b) for b in batches] == [10, 10, 0]
    revoked = [jti for batch in batches for jti in batch]
    assert len(revoked) == len(set(revoked)) == 20
    assert active_jtis(db_session, normal_user) == newest_five

    with count_statements(db_session.connection()) as small:
        enforce_session_ceiling(db_session, user_id, 5, batch_limit=10)
    assert big.count == small.count == 1, (big.describe(), small.describe())


# ── 5. rotation must not evict other sessions ──────────────────────────────────────


def test_rotation_does_not_evict_other_sessions(db_session, normal_user, monkeypatch):
    service = TokenService()
    monkeypatch.setattr(service, "revoke_token", lambda db, jti, expires_at=None: True)

    save_session_config(db_session, normal_user, max_concurrent_sessions=3)

    rows = [
        service.create_refresh_token(
            db=db_session, user_id=normal_user.id, user_uuid=str(normal_user.uuid), role="user"
        )[1]
        for _ in range(3)
    ]
    other_jtis = {str(rows[0].jti), str(rows[1].jti)}
    rotated_row = rows[2]

    service.rotate_refresh_token(
        db=db_session,
        old_token="irrelevant-old-token",
        old_token_record=rotated_row,
        user_id=normal_user.id,
        user_uuid=str(normal_user.uuid),
        role="user",
    )

    live = active_jtis(db_session, normal_user)
    assert other_jtis <= live, f"rotation evicted an unrelated session: {other_jtis - live}"


# ── 6. every minting path is capped, not just login ────────────────────────────────


def test_create_refresh_token_enforces_the_cap_directly(db_session, normal_user):
    """The universal backstop (issue #632): calling ``create_refresh_token`` through
    ANY caller — not just ``login.py`` — must converge to the cap. Must be RED
    against the pre-#632 code, which enforced nothing at all outside ``login.py``.
    """
    service = TokenService()
    save_session_config(db_session, normal_user, max_concurrent_sessions=4)

    for _ in range(4 + 3):
        service.create_refresh_token(
            db=db_session, user_id=normal_user.id, user_uuid=str(normal_user.uuid), role="user"
        )

    assert active_count(db_session, normal_user) == 4


# ── 7. reject policy still rejects, exactly ────────────────────────────────────────


def test_reject_policy_still_refuses_with_429(client, db_session, normal_user):
    save_session_config(
        db_session, normal_user, max_concurrent_sessions=2, concurrent_session_policy="reject"
    )
    for _ in range(2):
        seed_session(db_session, normal_user)

    response = client.post(
        "/api/auth/token",
        data={"username": normal_user.email, "password": "password123"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 429, response.text
