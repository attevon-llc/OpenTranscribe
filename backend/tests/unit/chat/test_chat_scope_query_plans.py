"""Chat scope resolution and the counted tier's Postgres side plan well on a library world.

``chat/scope_queries.py`` (the SQL of ``context_resolver``, one statement per axis) and the
Postgres shapes of ``chat/aggregation_queries.py`` (``_accessible_scoped_files``,
``_files_in_period``, ``_occurrence_count``) are captured and explained in natural mode as the
request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED`` (50,000 files over 52 owners, two
organizations, shares, collections, tags, statistics included). Needs Postgres.

Per statement, where it applies: (a) the index that should serve it is read, (b) no sequential
scan of a big table, (d) no spill and no JIT, (e) a set of picks reads far fewer rows than the
library holds, (f) explicit picks cost one statement however many there are (they cost several
per pick through ``get_file_by_uuid_with_permission``).

The scope trap stays pinned against real rows: ``file_uuids=None`` means every accessible file
and ``[]`` means none (``test_none_is_every_accessible_file_and_empty_is_none``; the pure twin is
``test_chat_scope_none_vs_empty.py``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast

import plan_worlds as pw
import pytest
from app_plan import render
from app_plan import rows_read
from app_plan import scanned
from library_plan import READY_FILES
from library_plan import assert_pick_scoped
from library_plan import plan_of
from library_plan import plans_of
from library_plan import reads_one_of
from library_plan import sql_one
from library_plan import sql_strs
from plan_worlds import LIBRARY_SEED
from plan_worlds import indexes_led_by
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text

from app.models.media import MediaFile
from app.models.user import User
from app.services.chat import aggregation_queries as aq
from app.services.chat import scope_queries as sq
from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

PAGE = 20
POINT = 10


# --- scope resolution (chat/scope_queries) --------------------------------------------------


def test_explicit_picks_resolve_in_one_statement_however_many_there_are(seed_session, seed_handle):
    """``resolve_scope_file_uuids`` used to run ``get_file_by_uuid_with_permission`` (several
    statements) per pick."""
    from app.schemas.chat import ChatScope
    from app.services.chat.context_resolver import resolve_scope_file_uuids

    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]
    reachable = sql_strs(db, READY_FILES + " LIMIT 12", o=me, org=org)
    ctx = cast(Any, SimpleNamespace(user=db.get(User, me), org_id=org))
    resolved: list[str] = []

    def call(size: int) -> None:
        resolved.clear()
        scope = ChatScope(file_uuids=reachable[:size])
        resolved.extend(resolve_scope_file_uuids(db, ctx, scope) or [])

    def control(size: int) -> None:
        assert sorted(resolved) == sorted(reachable[:size]), "control: every pick resolved"

    assert len(reachable) == 12
    count_at_two_sizes(call, db.connection(), budget=1, control=control)


def test_explicit_picks_keep_only_what_the_caller_may_read(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]
    own = sql_strs(db, READY_FILES + " LIMIT 3", o=me, org=org)
    shared = str(
        sql_one(
            db,
            "SELECT min(f.uuid::text) FROM media_file f JOIN collection_member cm "
            "ON cm.media_file_id = f.id WHERE cm.collection_id = :c AND f.status = 'completed' "
            "AND f.deleted_at IS NULL",
            c=h["shared_collection_a"],
        )
    )
    elsewhere = sql_strs(db, READY_FILES + " LIMIT 2", o=h["big_b"], org=h["org_b"])
    personal = str(
        sql_one(db, "SELECT uuid FROM media_file WHERE id = :f", f=h["personal_file_big_a"])
    )
    picks = [*own, shared, *elsewhere, personal]

    def resolve(owned_only: bool) -> set[str]:
        return sq.explicit_file_uuids(
            db, picks, user_id=me, organization_id=org, owned_only=owned_only
        )

    assert resolve(False) == {*own, shared}
    assert resolve(True) == set(own)  # a service account reads only its own files
    plan = plan_of(db, lambda: resolve(False))
    reads_one_of(plan, indexes_led_by(db, "media_file", "uuid"))
    assert_pick_scoped(db, plan, me, len(picks))


def test_a_collection_and_a_tag_resolve_through_their_members(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]
    collection = h["shared_collection_a"]
    members = sql_one(
        db,
        "SELECT count(*) FROM collection_member cm JOIN media_file f ON f.id = cm.media_file_id "
        "WHERE cm.collection_id = :c AND f.status = 'completed' AND f.deleted_at IS NULL",
        c=collection,
    )

    files = sq.collection_file_uuids(db, [collection], organization_id=org)
    assert len(files) == members > 0
    plan = plan_of(db, lambda: sq.collection_file_uuids(db, [collection], organization_id=org))
    reads_one_of(plan, indexes_led_by(db, "collection_member", "collection_id"))
    assert scanned(plan) < 10 * members, render(plan)

    tag = sql_one(db, "SELECT name FROM tag WHERE user_id = :u ORDER BY id LIMIT 1", u=me)
    tagged = sq.tag_file_uuids(db, [tag], user_id=me, organization_id=None)
    assert tagged, "control: the owner's personal tag is on their personal files"
    plans_of(db, lambda: sq.tag_file_uuids(db, [tag], user_id=me, organization_id=None))


def test_all_transcripts_counts_a_light_member_without_scanning_files(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]

    count = sq.accessible_file_count(db, user_id=me, organization_id=org)
    owned = sql_one(
        db,
        "SELECT count(*) FROM media_file WHERE user_id = :u AND organization_id = :o "
        "AND status = 'completed' AND deleted_at IS NULL",
        u=me,
        o=org,
    )
    assert count > owned  # control: the shares and the organization route add files
    plan_of(db, lambda: sq.accessible_file_count(db, user_id=me, organization_id=org))


def test_none_is_every_accessible_file_and_empty_is_none(seed_session, seed_handle):
    """The scope trap (``chat/CLAUDE.md``): inverting these leaks the whole library."""
    from app.schemas.chat import ChatScope
    from app.services.chat.context_resolver import resolve_scope_file_uuids

    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]

    def scoped_count(file_uuids: list[str] | None) -> int:
        predicate = aq._accessible_scoped_files(db, me, org, file_uuids)
        return int(
            db.execute(select(func.count()).select_from(MediaFile).where(predicate)).scalar()
        )

    everything = scoped_count(None)
    assert everything > pw.SMALL_FILES  # every accessible file, shares included
    assert scoped_count([]) == 0
    plan = plan_of(db, lambda: scoped_count([]))
    assert rows_read(plan, "media_file") == 0, render(plan)

    ctx = cast(Any, SimpleNamespace(user=db.get(User, me), org_id=org))
    assert resolve_scope_file_uuids(db, ctx, ChatScope()) is None
    gone = str(sql_one(db, "SELECT uuid FROM media_file WHERE id = :f", f=h["personal_file_big_a"]))
    collection = str(
        sql_one(db, "SELECT uuid FROM collection WHERE id = :c", c=h["restricted_collection_a"])
    )
    narrowed = ChatScope(file_uuids=[gone], collection_uuids=[collection])
    assert resolve_scope_file_uuids(db, ctx, narrowed) == []


# --- aggregation (Postgres side) ------------------------------------------------------------


def test_the_occurrence_count_reads_the_scoped_files_segments(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    picks = sql_strs(
        db,
        "SELECT DISTINCT f.uuid, f.id FROM media_file f JOIN transcript_segment t "
        "ON t.media_file_id = f.id WHERE f.user_id = :o AND f.status = 'completed' "
        "AND f.deleted_at IS NULL AND f.organization_id = :org ORDER BY f.id LIMIT 3",
        o=h["big_a"],
        org=h["org_a"],
    )
    segments = len(picks) * pw.SEGMENTS_PER_FILE

    def count() -> int | None:
        return aq._occurrence_count(db, "plan library", h["big_a"], h["org_a"], picks)

    assert count() == segments  # every seeded segment says "in the plan library" once
    plan = plan_of(db, count)
    reads_one_of(plan, indexes_led_by(db, "transcript_segment", "media_file_id"))
    assert rows_read(plan, "transcript_segment") <= 2 * segments, render(plan)


def test_a_dated_period_reads_the_scoped_files_by_uuid(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    picks = sql_strs(db, READY_FILES + " LIMIT 5", o=h["big_a"], org=h["org_a"])
    db.execute(
        text(
            "UPDATE media_file SET recorded_date = '2026-03-10', recorded_date_source = 'manual' "
            "WHERE uuid = ANY(CAST(:u AS uuid[]))"
        ),
        {"u": picks[:3]},
    )
    bounds = ("2026-03-01", "2026-04-01")

    result = aq._files_in_period(db, bounds, h["big_a"], h["org_a"], picks)
    assert result is not None
    uuids, _tally, undated = result
    assert sorted(uuids) == sorted(picks[:3]) and undated == 2
    plans = plans_of(db, lambda: aq._files_in_period(db, bounds, h["big_a"], h["org_a"], picks))
    assert len(plans) == 2  # the dated files, then the undated count
    for plan in plans:
        reads_one_of(plan, indexes_led_by(db, "media_file", "uuid"))
        assert_pick_scoped(db, plan, h["big_a"], len(picks))
