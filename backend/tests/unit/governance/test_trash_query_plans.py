"""Behaviour and plans of the trash statements (``trash_queries``)."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import capture

from app.models.organization import OrganizationMembership
from app.services.trash import trash_queries as tq
from tests.unit.governance._world import make_file
from tests.unit.governance._world import make_org
from tests.unit.governance._world import make_user
from tests.unit.tags._plans import assert_indexed
from tests.unit.tags._plans import assert_plans_cleanly

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "trq_owner")
    org = make_org(db_session, "trq")
    db_session.add(
        OrganizationMembership(organization_id=org.id, user_id=owner.id, role="org:admin")
    )
    due = make_file(db_session, owner, org.id)
    due.deleted_at = datetime.now(UTC) - timedelta(days=40)
    due.purge_after = datetime.now(UTC) - timedelta(days=1)
    due.trash_origin = "user"
    open_window = make_file(db_session, owner, org.id)
    open_window.deleted_at = datetime.now(UTC)
    open_window.purge_after = datetime.now(UTC) + timedelta(days=30)
    open_window.trash_origin = "user"
    db_session.commit()
    return owner, org, due, open_window


def test_the_trash_reads_split_due_from_open_windows(db_session, world):
    owner, org, due, open_window = world

    found = tq.file_by_uuid(db_session, due.uuid)
    assert found is not None
    assert found.id == due.id
    assert tq.due_files(db_session, 10, None) == [(due.id, str(due.uuid))]
    assert tq.due_files(db_session, 10, [open_window.id]) == []
    locked = tq.lock_due_file(db_session, due.id)
    assert locked is not None
    assert locked.id == due.id
    assert tq.lock_due_file(db_session, open_window.id) is None
    assert [f.id for f in tq.lock_files(db_session, [open_window.id, due.id])] == sorted(
        [open_window.id, due.id]
    )
    assert tq.clock_now(db_session) is not None
    assert tq.org_admin_ids(db_session, {org.id}) == {org.id: {owner.id}}
    listed = tq.trash_files_query(db_session, org_id=org.id, owner_id=None, hide_quarantined=True)
    assert {f.id for f in listed} == {due.id, open_window.id}
    assert (
        tq.trash_files_query(
            db_session, org_id=org.id, owner_id=owner.id + 1, hide_quarantined=True
        ).all()
        == []
    )


def test_the_state_changes_move_only_the_rows_they_may(db_session, world):
    _, _, due, open_window = world
    ids = [due.id, open_window.id]

    assert tq.restore_rows(db_session, ids) == {open_window.id}
    # The restored row is live again; only the still-trashed due row can be marked.
    assert tq.mark_rows_due(db_session, ids) == {due.id}


def test_the_trash_reads_are_served_by_indexes(db_session, world):
    owner, org, due, open_window = world
    ids = [due.id, open_window.id]

    for call in (
        lambda: tq.file_by_uuid(db_session, due.uuid),
        lambda: tq.due_files(db_session, 10, None),
        lambda: tq.lock_due_file(db_session, due.id),
        lambda: tq.lock_files(db_session, ids),
        lambda: tq.org_admin_ids(db_session, {org.id}),
        lambda: tq.mark_rows_due(db_session, ids),
        lambda: tq.restore_rows(db_session, ids),
    ):
        assert_indexed(db_session, capture(db_session, call))
    assert_plans_cleanly(
        db_session,
        capture(
            db_session,
            lambda: tq.trash_files_query(
                db_session, org_id=org.id, owner_id=owner.id, hide_quarantined=True
            ).all(),
        ),
    )
