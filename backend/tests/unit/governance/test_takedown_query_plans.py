"""Behaviour, plans and statement counts of the takedown record reads (``takedown_record_queries``)."""

from __future__ import annotations

import uuid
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


def test_closing_links_as_removed_is_one_statement_served_by_the_file_index(db_session, world):
    _, _, media_file, _, link, _ = world
    link.status, link.outcome_at = "upheld", datetime(2026, 10, 3, tzinfo=UTC)
    db_session.commit()
    file_id, when = media_file.id, datetime.now(UTC)

    captured = capture(
        db_session, lambda: tq.close_links_as_removed(db_session, file_id, when=when, note="n")
    )

    statements = assert_indexed(db_session, captured, "takedown_notice_file")
    assert len(statements) == 1, statements
    db_session.refresh(link)
    # The upheld decision and its note are kept; the removal has its own time.
    assert (link.status, link.removed_at) == ("removed", when)
    assert link.outcome_at == datetime(2026, 10, 3, tzinfo=UTC)


def test_closing_links_closes_whatever_is_in_force_by_file_and_leaves_a_released_link(
    db_session, world
):
    owner, org, media_file, notice, link, _ = world
    released = TakedownNoticeFile(
        notice_id=notice.id,
        file_id=media_file.id,
        file_uuid=uuid.uuid4(),
        owner_user_uuid=owner.uuid,
        owner_reason="earlier",
        status="released",
        outcome_at=datetime(2026, 9, 1, tzinfo=UTC),
        quarantined_at=datetime(2026, 9, 1, tzinfo=UTC),
    )
    db_session.add(released)
    db_session.commit()
    link_uuid, released_id = link.uuid, released.id

    closed = tq.close_links_as_removed(db_session, media_file.id, when=datetime.now(UTC), note="n")
    db_session.commit()

    assert closed == [link_uuid]
    db_session.expire_all()
    assert db_session.get(TakedownNoticeFile, released_id).status == "released"
    assert (
        tq.close_links_as_removed(db_session, media_file.id, when=datetime.now(UTC), note=None)
        == []
    )


def test_a_removal_note_fills_an_empty_outcome_note_and_never_overwrites_one(db_session, world):
    owner, org, media_file, notice, link, _ = world
    other = TakedownNoticeFile(
        notice_id=notice.id,
        file_id=media_file.id,
        file_uuid=uuid.uuid4(),
        owner_user_uuid=owner.uuid,
        owner_reason="x",
        status="upheld",
        outcome_at=datetime(2026, 10, 3, tzinfo=UTC),
        outcome_note="counsel's note",
        quarantined_at=datetime(2026, 10, 1, tzinfo=UTC),
    )
    db_session.add(other)
    db_session.commit()

    tq.close_links_as_removed(db_session, media_file.id, when=datetime.now(UTC), note="removal")
    db_session.commit()

    db_session.refresh(link)
    db_session.refresh(other)
    assert (link.outcome_note, other.outcome_note) == ("removal", "counsel's note")


def test_the_upheld_takedown_predicate_is_served_by_indexes(db_session, world):
    from app.services.files import file_cleanup_queries

    _, _, media_file, _, link, _ = world
    link.status, link.outcome_at = "upheld", datetime.now(UTC)
    db_session.commit()
    file_id = media_file.id

    captured = capture(
        db_session,
        lambda: file_cleanup_queries.file_is_eligible(
            db_session, file_id, tq.upheld_takedown_pred()
        ),
    )

    assert_indexed(db_session, captured, ["takedown_notice_file", "media_file"])
    assert file_cleanup_queries.file_is_eligible(db_session, file_id, tq.upheld_takedown_pred())
    link.status = "open"
    db_session.commit()
    assert not file_cleanup_queries.file_is_eligible(db_session, file_id, tq.upheld_takedown_pred())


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


def test_a_removed_link_is_not_in_force_for_the_reads_that_say_what_is(db_session, world):
    """``links_in_force_of_file`` and the review queue's refs read the partial index's own set, so a
    removed link (whatever its file key says) is never one of them."""
    from app.services.takedown.takedown_notice_queries import live_notice_refs

    _, _, media_file, _, link, _ = world
    link.status, link.outcome_at, link.removed_at = "removed", datetime.now(UTC), datetime.now(UTC)
    db_session.commit()

    assert tq.links_in_force_of_file(db_session, media_file.id) == []
    assert live_notice_refs(db_session, [media_file.id]) == {}
    link.status = "upheld"
    db_session.commit()
    assert [x.id for x in tq.links_in_force_of_file(db_session, media_file.id)] == [link.id]
    assert list(live_notice_refs(db_session, [media_file.id])) == [media_file.id]
