"""Every playback query uses an index (repo rule: a query-plan test for each). Needs Postgres.

Each repository call is captured as it runs, then EXPLAINed with ``enable_seqscan = off``: a plan
that still reads ``media_file`` sequentially has no usable index for that query. The library is
built once into a cached template (``PLAN_SEED``, ``fixtures/seed_cache.py``); each module runs on
its own copy and every test is rolled back.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_scope_in_index_cond
from app_plan import explain_last
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.services.playback import queries
from tests.fixtures.seed_cache import Seed
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _seed(conn: Connection) -> dict[str, Any]:
    """A library with statistics, so the planner costs the uuid lookups on real selectivity.

    On an empty, never-analysed ``media_file`` every index costs the same, and the planner was
    free to pick ``uq_media_file_storage_path`` (the lookup also filters on ``storage_path``) over
    the uuid index: the same query passed or failed by tie-break. Seeding distinct rows and
    ANALYZE makes the choice the one production makes (as the stage-record plan tests do).

    The id-cursor pages need the same: on a table whose statistics say few rows carry a profile
    (the shared test database, filled by other suites), sorting a bitmap scan of
    ``uq_media_file_storage_path`` beats walking the key, and the page passed or failed by
    whatever ran first. Half the rows carry a profile, as a library does while the profile
    backfill is under way, so both the profiled and the profileless pages have real matches.
    """
    with Session(bind=conn) as session:
        owner_id = make_user(session, "plans").id
    conn.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
            "content_type, status, playback_profile) "
            "SELECT gen_random_uuid(), :owner, 'p' || n || '.mp4', "
            "'plans/' || gen_random_uuid() || '.mp4', 1, 'video/mp4', 'completed', "
            "CASE WHEN n % 2 = 0 THEN '{}'::jsonb END "
            "FROM generate_series(1, 2000) n"
        ),
        {"owner": owner_id},
    )
    return {"owner": owner_id}


#: Built once per schema and recipe, copied per module (``fixtures/seed_cache.py``).
PLAN_SEED = Seed(_seed, sources=(make_user,))


def test_the_per_request_access_check_is_one_index_scan_on_the_uuid(seed_session):
    plan = explain_last(
        seed_session, lambda: queries.access_row(seed_session, uuid.uuid4()), forced=True
    )

    assert_no_seq_scan(plan, "media_file")
    assert_scope_in_index_cond(plan, "media_file", "uuid")


def test_the_legacy_rendition_page_is_served_by_an_index(db_session):
    plan = explain_last(
        db_session, lambda: queries.legacy_rendition_page(db_session, 0, 100), forced=True
    )

    assert_no_seq_scan(plan, "media_file")


def test_the_profileless_page_walks_the_primary_key(seed_session):
    plan = explain_last(
        seed_session, lambda: queries.profileless_page(seed_session, 0, 100), forced=True
    )

    assert_no_seq_scan(plan, "media_file")
    assert_index_used(plan, "media_file_pkey")


def test_the_pre_render_lookup_is_one_index_scan_on_the_uuid(seed_session):
    plan = explain_last(
        seed_session, lambda: queries.pre_render_row(seed_session, uuid.uuid4()), forced=True
    )

    assert_no_seq_scan(plan, "media_file")
    assert_scope_in_index_cond(plan, "media_file", "uuid")


def test_the_pre_render_page_walks_the_primary_key(seed_session):
    plan = explain_last(
        seed_session, lambda: queries.pre_render_page(seed_session, 0, 100), forced=True
    )

    assert_no_seq_scan(plan, "media_file")
    assert_index_used(plan, "media_file_pkey")


_BY_PRIMARY_KEY = {
    "file_uuid_of": lambda db: queries.file_uuid_of(db, 1),
    "set_pre_render_path": lambda db: queries.set_pre_render_path(db, 1, "p.m4a", {"k": 1}),
    "retire_stored_render": lambda db: queries.retire_stored_render(db, 1, "p.m4a"),
    "store_profile": lambda db: queries.store_profile(db, 1, {"k": 1}),
    "store_profile_if_missing": lambda db: queries.store_profile_if_missing(db, 1, {"k": 1}),
    "clear_legacy_rendition": lambda db: queries.clear_legacy_rendition(db, 1, "p.m4a", {"k": 1}),
}


#: These two also match on the stored path, which has its own unique index
#: (``uq_media_file_playback_path``); the planner takes it over the primary key.
_BY_PLAYBACK_PATH = {"retire_stored_render", "clear_legacy_rendition"}


@pytest.mark.parametrize("name", sorted(_BY_PRIMARY_KEY))
def test_a_playback_write_or_key_read_is_one_index_lookup(seed_session, name):
    plan = explain_last(seed_session, lambda: _BY_PRIMARY_KEY[name](seed_session), forced=True)

    assert_no_seq_scan(plan, "media_file")
    assert_index_used(
        plan, "uq_media_file_playback_path" if name in _BY_PLAYBACK_PATH else "media_file_pkey"
    )
