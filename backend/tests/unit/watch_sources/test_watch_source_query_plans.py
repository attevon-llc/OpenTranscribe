"""The watch-source statements the import path issues are served by indexes. Needs Postgres."""

from __future__ import annotations

import uuid

import pytest
from app_plan import capture

from app.models.watch_source import WatchSource
from app.models.watch_source import WatchSourceFile
from app.services.watch_sources import watch_source_queries as q
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def _source(db, owner, **columns) -> WatchSource:
    row = WatchSource(
        uuid=uuid.uuid4(),
        user_id=owner.id,
        created_by=owner.id,
        name=f"watch-{uuid.uuid4().hex[:8]}",
        source_type="local",
        is_enabled=True,
        local_path=".",
        auto_transcribe=True,
        **columns,
    )
    db.add(row)
    db.commit()
    return row


def _tracked(db, source, name: str, status: str = "imported", **columns) -> WatchSourceFile:
    row = WatchSourceFile(
        watch_source_id=source.id,
        remote_path=f"in/{name}",
        filename=name,
        status=status,
        **columns,
    )
    db.add(row)
    db.commit()
    return row


def test_the_source_and_tracking_lookups_are_served_by_indexes(db_session):
    owner = make_user(db_session, "wsq")
    source = _source(db_session, owner)
    row = _tracked(db_session, source, "a.wav", imohash="h" * 32)
    calls = {
        "find_source": lambda: q.find_source(db_session, str(source.uuid)),
        "list_sources": lambda: q.list_sources(
            db_session, user_id=owner.id, organization_id=None, all_owners=False
        ),
        "file_status_counts": lambda: q.file_status_counts(db_session, source.id),
        "find_tracked_file": lambda: q.find_tracked_file(db_session, source.id, str(row.uuid)),
        "tracked_files_by_uuid": lambda: q.tracked_files_by_uuid(
            db_session, source.id, [str(row.uuid)]
        ),
        "find_source_by_id": lambda: q.find_source_by_id(db_session, source.id),
        "find_tracked_file_by_id": lambda: q.find_tracked_file_by_id(db_session, row.id),
        "find_tracked_file_by_path": lambda: q.find_tracked_file_by_path(
            db_session, source.id, row.remote_path
        ),
        "find_imported_duplicate": lambda: q.find_imported_duplicate(
            db_session, "h" * 32, row.id + 1, None, owner.id
        ),
        "list_local_fs_event_sources": lambda: q.list_local_fs_event_sources(db_session),
    }
    for name, call in calls.items():
        assert_indexed(db_session, capture(db_session, call), ("watch_source_file",)), name


def test_the_org_membership_probe_uses_the_membership_index(db_session):
    owner = make_user(db_session, "wsm")
    org = make_org(db_session, "wsm")
    assert_indexed(
        db_session,
        capture(db_session, lambda: q.owner_is_org_member(db_session, org.id, owner.id)),
    )


def test_the_idle_timeout_exemption_is_one_statement_scoped_to_the_transaction(db_session):
    captured = capture(db_session, lambda: q.suspend_idle_transaction_timeout(db_session))

    assert [c.statement.strip() for c in captured] == [
        "SET LOCAL idle_in_transaction_session_timeout = 0"
    ]


def test_a_duplicate_is_found_across_sources_of_the_owner_only(db_session):
    owner = make_user(db_session, "wsdup")
    stranger = make_user(db_session, "wsdup2")
    mine = _source(db_session, owner)
    other_mine = _source(db_session, owner)
    theirs = _source(db_session, stranger)
    first = _tracked(db_session, mine, "a.wav", imohash="d" * 32)
    _tracked(db_session, theirs, "b.wav", imohash="d" * 32)
    current = _tracked(db_session, other_mine, "c.wav", imohash="d" * 32, status="importing")

    found = q.find_imported_duplicate(db_session, "d" * 32, current.id, None, owner.id)

    assert found is not None and found.id == first.id
