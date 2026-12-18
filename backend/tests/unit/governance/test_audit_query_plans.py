"""Behaviour, plans and statement counts of the audit statements (``audit_outbox_queries``)."""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy import select

from app.models.audit_outbox import AuditOutbox
from app.services.audit import audit_outbox_queries as aq
from app.services.audit.content_audit_queries import file_by_uuid
from app.utils.uuid7 import uuid7
from tests.unit.governance._world import make_file
from tests.unit.governance._world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


@pytest.fixture
def rows(db_session):
    made = [
        AuditOutbox(event_uuid=uuid7(), event_type="file.view", payload={"n": i}) for i in range(4)
    ]
    db_session.add_all(made)
    db_session.commit()
    return made


def _state(db, row_ids):
    db.expire_all()
    return {
        r.id: (r.status, r.attempts, r.last_error)
        for r in db.scalars(select(AuditOutbox).where(AuditOutbox.id.in_(row_ids)))
    }


def test_the_claim_leases_due_rows_and_the_marks_record_each_outcome(db_session, rows):
    ids = [r.id for r in rows]

    claimed = aq.claim_due(
        db_session, only=[str(r.event_uuid) for r in rows], lease_seconds=60, limit=10
    )
    assert {c.id for c in claimed} == set(ids)
    assert (
        aq.claim_due(db_session, only=[str(r.event_uuid) for r in rows], lease_seconds=60, limit=10)
        == []
    )

    aq.mark_sent(db_session, ids[:1])
    aq.mark_retrying(db_session, [(ids[1], 30, "slow"), (ids[2], 60, "slower")])
    aq.mark_rejected(db_session, [(ids[3], "refused")])

    state = _state(db_session, ids)
    assert state[ids[0]][0] == "sent"
    assert state[ids[1]] == ("pending", 1, "slow")
    assert state[ids[2]] == ("pending", 1, "slower")
    assert state[ids[3]] == ("rejected", 1, "refused")
    assert aq.count_stuck(db_session, 3600) >= 1
    assert aq.delete_sent_before(db_session, 0) >= 0


def test_many_failures_and_rejections_cost_one_statement_each(db_session, rows):
    ids = [r.id for r in rows]

    retry = capture(db_session, lambda: aq.mark_retrying(db_session, [(i, 5, "e") for i in ids]))
    reject = capture(db_session, lambda: aq.mark_rejected(db_session, [(i, "e") for i in ids]))

    assert len(retry) == 1
    assert len(reject) == 1


def test_the_outbox_statements_are_served_by_indexes(db_session, rows):
    ids = [r.id for r in rows]

    for call in (
        lambda: aq.claim_due(db_session, only=None, lease_seconds=60, limit=10),
        lambda: aq.mark_retrying(db_session, [(i, 5, "e") for i in ids]),
        lambda: aq.mark_rejected(db_session, [(i, "e") for i in ids]),
        lambda: aq.mark_sent(db_session, ids),
    ):
        assert_indexed(db_session, capture(db_session, call), "audit_outbox")


def test_the_content_audit_finds_a_file_by_uuid(db_session):
    media_file = make_file(db_session, make_user(db_session, "aq_owner"))

    found = file_by_uuid(db_session, str(media_file.uuid))

    assert found is not None
    assert found.id == media_file.id
    assert_indexed(
        db_session, capture(db_session, lambda: file_by_uuid(db_session, str(media_file.uuid)))
    )


def test_the_spool_writes_one_row_per_event_on_its_connection(db_session):
    values = {
        "event_uuid": uuid7(),
        "event_type": "file.view",
        "payload": {"n": 1},
        "line_written": True,
    }

    statements = capture(db_session, lambda: aq.insert_event(db_session.connection(), values))

    assert len(statements) == 1
    stored = db_session.scalars(
        select(AuditOutbox).where(AuditOutbox.event_uuid == values["event_uuid"])
    ).one()
    assert stored.line_written is True
