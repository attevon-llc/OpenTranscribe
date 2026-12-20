"""Behaviour, plans and statement counts of the takedown record reads (``takedown_record_queries``)."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime

import pytest
from app_plan import capture

from app.core.enums import TakedownLinkStatus
from app.core.enums import TakedownNoticeType
from app.core.enums import TakedownNotifyEvent
from app.models.takedown import TakedownNotice
from app.models.takedown import TakedownNoticeFile
from app.models.takedown import TakedownNotification
from app.services.takedown import takedown_record_queries as tq
from app.services.takedown.takedown_notification_service import notify_owners
from tests.unit.governance._world import make_file
from tests.unit.governance._world import make_org
from tests.unit.governance._world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "tq_owner")
    org = make_org(db_session, "tq")
    media_file = make_file(db_session, owner, org.id)
    media_file.is_quarantined = True
    notice = TakedownNotice(
        notice_type=TakedownNoticeType.OPERATOR_ACTION.value,
        received_at=datetime.now(UTC),
        basis="reviewed",
        recorded_by_authority="platform",
        handled_by_user_id=owner.id,
        handled_by_user_uuid=owner.uuid,
    )
    db_session.add(notice)
    db_session.flush()
    link = TakedownNoticeFile(
        notice_id=notice.id,
        file_id=media_file.id,
        file_uuid=media_file.uuid,
        owner_user_uuid=owner.uuid,
        organization_id=org.id,
        organization_uuid=org.uuid,
        owner_reason="reason",
        status=TakedownLinkStatus.OPEN.value,
        quarantined_at=datetime.now(UTC),
    )
    db_session.add(link)
    db_session.flush()
    delivery = TakedownNotification(
        link_id=link.id,
        event="quarantined",
        recipient_kind="owner",
        recipient_user_uuid=owner.uuid,
        channel="email",
        status="sent",
    )
    db_session.add(delivery)
    db_session.commit()
    return owner, org, media_file, notice, link, delivery


def test_the_reads_find_the_notice_its_link_and_the_flags(db_session, world):
    owner, org, media_file, notice, link, delivery = world

    found_notice = tq.notice_by_uuid(db_session, notice.uuid)
    found_link = tq.link_of_notice_and_file(db_session, notice.id, media_file.uuid)
    locked = tq.lock_file_row(db_session, media_file.id)
    assert found_notice is not None
    assert found_link is not None
    assert locked is not None
    assert found_notice.id == notice.id
    assert found_link.id == link.id
    assert locked.id == media_file.id
    assert tq.organization_uuid_by_id(db_session, org.id) == org.uuid
    assert [x.id for x in tq.links_in_force_of_file(db_session, media_file.id)] == [link.id]
    tq.lock_notice(db_session, notice.id)
    rows = tq.delivery_rows(
        db_session, [link.id], event="quarantined", channel="email", owner_uuid=owner.uuid
    )
    assert set(rows) == {link.id}
    assert tq.active_recipients(db_session, [owner.uuid]) == {owner.uuid: (owner.id, owner.email)}
    assert tq.is_quarantined(db_session, media_file.id) is True
    assert tq.any_quarantined_among(db_session, [media_file.id]) is True
    assert tq.any_quarantined_among(db_session, [media_file.id + 10_000]) is False


def test_the_reads_are_served_by_indexes(db_session, world):
    owner, org, media_file, notice, link, delivery = world

    for call in (
        lambda: tq.notice_by_uuid(db_session, notice.uuid),
        lambda: tq.link_of_notice_and_file(db_session, notice.id, media_file.uuid),
        lambda: tq.organization_uuid_by_id(db_session, org.id),
        lambda: tq.links_in_force_of_file(db_session, media_file.id),
        lambda: tq.lock_file_row(db_session, media_file.id),
        lambda: tq.lock_notice(db_session, notice.id),
        lambda: tq.delivery_rows(
            db_session, [link.id], event="quarantined", channel="email", owner_uuid=owner.uuid
        ),
        lambda: tq.active_recipients(db_session, [owner.uuid]),
        lambda: tq.is_quarantined(db_session, media_file.id),
        lambda: tq.any_quarantined_among(db_session, [media_file.id]),
    ):
        assert_indexed(db_session, capture(db_session, call))


def test_closing_links_as_removed_is_one_statement_served_by_the_key(db_session, world):
    _, _, _, _, link, _ = world
    link_id, when = link.id, datetime.now(UTC)

    captured = capture(
        db_session, lambda: tq.mark_links_removed(db_session, [link_id], when=when, note="removed")
    )

    statements = assert_indexed(db_session, captured, "takedown_notice_file")
    assert len(statements) == 1, statements
    db_session.refresh(link)
    assert (link.status, link.outcome_at, link.outcome_note) == ("removed", when, "removed")
    assert tq.mark_links_removed(db_session, [], when=when, note=None) == 0


def test_a_removal_without_a_note_keeps_the_outcome_note_it_had(db_session, world):
    _, _, _, _, link, _ = world
    link.outcome_note = "upheld by counsel"
    db_session.commit()

    tq.mark_links_removed(db_session, [link.id], when=datetime.now(UTC), note=None)

    db_session.refresh(link)
    assert (link.status, link.outcome_note) == ("removed", "upheld by counsel")


def test_a_notice_over_many_owners_looks_the_recipients_up_once(db_session, world):
    _, org, _, notice, _, _ = world
    for i in range(3):
        other = make_user(db_session, f"tq_other{i}")
        peer = make_file(db_session, other, org.id)
        db_session.add(
            TakedownNoticeFile(
                notice_id=notice.id,
                file_id=peer.id,
                file_uuid=peer.uuid,
                owner_user_uuid=other.uuid,
                organization_id=org.id,
                organization_uuid=org.uuid,
                owner_reason="reason",
                status=TakedownLinkStatus.OPEN.value,
                quarantined_at=datetime.now(UTC),
            )
        )
    db_session.commit()
    db_session.refresh(notice)

    statements = capture(
        db_session, lambda: notify_owners(db_session, notice, TakedownNotifyEvent.QUARANTINED)
    )

    assert sum(1 for c in statements if 'FROM "user"' in c.statement) == 1
