"""The media-source repository modules are served by an index, and the settings seed is ONE read.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``). Red before: ``seed_from_env`` read one ``system_settings`` row per
policy key. Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.files import file_route_queries
from app.services.media_sources import playlist_queries
from app.services.media_sources import user_media_source_queries as q
from app.services.media_sources import youtube_policy
from app.services.media_sources import youtube_policy_queries
from tests.fixtures.plan_asserts import assert_indexed
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def test_user_media_source_reads_use_an_index(db_session):
    for call in (
        lambda: q.list_own_media_sources(db_session, 1),
        lambda: q.list_shared_media_sources(db_session, 1, None),
        lambda: q.count_media_sources(db_session, 1),
        lambda: q.find_own_media_source(db_session, "00000000-0000-0000-0000-000000000001", 1),
    ):
        assert_indexed(db_session, capture(db_session, call))


def test_the_usable_source_read_is_one_statement(db_session):
    # The tenant-sharing predicate makes the forced no-seq-scan plan expensive enough to JIT,
    # which the plan helper refuses; one statement on the natural plan is what is pinned here.
    assert len(capture(db_session, lambda: q.usable_mediacms_sources(db_session, 1))) == 1


def test_the_playlist_duplicate_lookup_uses_an_index(db_session):
    assert_indexed(
        db_session,
        capture(db_session, lambda: playlist_queries.find_by_youtube_id(db_session, 1, None, "v")),
    )


def test_reloading_a_batch_of_files_is_one_statement(db_session):
    owner = make_user(db_session, "reload")
    files = [make_file(db_session, owner) for _ in range(4)]
    db_session.expire_all()

    statements = capture(db_session, lambda: file_route_queries.reload_files(db_session, files))

    assert len(statements) == 1
    assert capture(db_session, lambda: [f.filename for f in files]) == []


def test_the_policy_seed_reads_the_stored_keys_once(db_session, monkeypatch):
    for _field, (_key, env_name, _desc) in youtube_policy.POLICY_KEYS.items():
        monkeypatch.setenv(env_name, "1")
    assert_indexed(
        db_session,
        capture(
            db_session, lambda: youtube_policy_queries.stored_setting_keys(db_session, ["a", "b"])
        ),
    )
    reads = [
        s
        for s in capture(db_session, lambda: youtube_policy.seed_from_env(db_session))
        if s.statement.lstrip().upper().startswith("SELECT")
        and "system_settings" in s.statement
        and "WHERE system_settings.key IN" in s.statement
    ]
    assert len(reads) == 1
