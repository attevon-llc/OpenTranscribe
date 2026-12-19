"""The engine's heartbeat against the session row (issue #69): the state moves. Real Postgres (``scripts/test/run-backend-tests.sh
--throwaway-db``)."""

from __future__ import annotations

import time
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

import app.core.constants.live as live_constants
from app.models.system_settings import SystemSettings
from app.services.live import heartbeat
from app.services.live import session_queries as q
from app.services.live.tokens import LiveTokenClaims

pytestmark = pytest.mark.unit

ENGINE = "engine-a"


def _row(db, user, state: str = "minted"):
    media_file = q.create_live_file(db, user_id=user.id, organization_id=None, title="live")
    row = q.create_session(
        db,
        media_file_id=media_file.id,
        user_id=user.id,
        organization_id=None,
        engine_id=ENGINE,
        language="en",
        engine_requested="auto",
        engine_resolved="parakeet",
    )
    row.state = state
    db.flush()
    return row


def _claims_for(row, max_s: int = 600) -> LiveTokenClaims:
    now = int(time.time())
    return LiveTokenClaims(
        sub="u",
        sid=str(row.uuid),
        fid="f",
        eng=ENGINE,
        jti="j",
        iat=now,
        nbf=now,
        exp=now + 60,
        lang="en",
        engs=("parakeet",),
        max_s=max_s,
        vp=False,
        idp="suggestion_only",
        txt="live",
        fk="ab" * 16,
    )


def _reload(db, row):
    db.refresh(row)
    return row


def test_the_first_heartbeat_opens_a_minted_session(db_session, normal_user):
    row = _row(db_session, normal_user)
    now = datetime.now(UTC)

    assert heartbeat.record_heartbeat(db_session, _claims_for(row), 3.0, now) is None

    _reload(db_session, row)
    assert (row.state, row.opened_at, row.last_heartbeat_at) == ("open", now, now)


def test_a_later_heartbeat_touches_the_row_and_keeps_when_it_opened(db_session, normal_user):
    row = _row(db_session, normal_user)
    first = datetime.now(UTC)
    heartbeat.record_heartbeat(db_session, _claims_for(row), 3.0, first)
    later = first + timedelta(seconds=10)

    assert heartbeat.record_heartbeat(db_session, _claims_for(row), 13.0, later) is None

    _reload(db_session, row)
    assert (row.state, row.opened_at, row.last_heartbeat_at) == ("open", first, later)


def test_a_heartbeat_past_the_maximum_length_ends_the_session(db_session, normal_user):
    row = _row(db_session, normal_user, "open")
    over = 600 + heartbeat.MAX_DURATION_GRACE_S + 1

    refusal = heartbeat.record_heartbeat(db_session, _claims_for(row, max_s=600), over)

    assert refusal == heartbeat.REASON_MAX_DURATION
    _reload(db_session, row)
    assert (row.state, row.end_reason) == ("ending", heartbeat.REASON_MAX_DURATION)


def test_a_heartbeat_inside_the_grace_goes_on(db_session, normal_user):
    row = _row(db_session, normal_user, "open")

    inside = 600 + heartbeat.MAX_DURATION_GRACE_S
    assert heartbeat.record_heartbeat(db_session, _claims_for(row, max_s=600), inside) is None


def test_turning_live_off_ends_the_open_session_at_its_next_heartbeat(db_session, normal_user):
    row = _row(db_session, normal_user, "open")
    db_session.add(SystemSettings(key=live_constants.LIVE_ENABLED_KEY, value="false"))
    db_session.flush()

    refusal = heartbeat.record_heartbeat(db_session, _claims_for(row), 5.0)

    assert refusal == heartbeat.REASON_REVOKED
    _reload(db_session, row)
    assert (row.state, row.end_reason) == ("ending", heartbeat.REASON_REVOKED)


def test_a_session_already_ending_is_refused_and_stays_ending(db_session, normal_user):
    row = _row(db_session, normal_user, "ending")

    assert heartbeat.record_heartbeat(db_session, _claims_for(row), 5.0) == (
        heartbeat.REASON_REVOKED
    )
    assert _reload(db_session, row).state == "ending"


def test_a_refused_heartbeat_cannot_be_revived_by_the_next_one(db_session, normal_user):
    row = _row(db_session, normal_user, "open")
    heartbeat.record_heartbeat(db_session, _claims_for(row, max_s=60), 1000.0)

    assert heartbeat.record_heartbeat(db_session, _claims_for(row, max_s=60), 1.0) == (
        heartbeat.REASON_REVOKED
    )
