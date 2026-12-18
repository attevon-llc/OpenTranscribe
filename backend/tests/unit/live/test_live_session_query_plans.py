"""The live session queries use their indexes (issue #69). Needs Postgres.

Each repository call is captured, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads ``live_session`` sequentially has no usable
index for that query. The table is seeded so the planner has more than one page to weigh: once,
into a cached template (``PLAN_SEED``, ``fixtures/seed_cache.py``); each module runs on its own
copy and every test is rolled back.
"""

from __future__ import annotations

import contextlib
import uuid as uuid_pkg
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_no_sort
from app_plan import capture
from app_plan import explain_last
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from app.models.user import User
from app.services.live import assembly_queries as aq
from app.services.live import checkpoint_queries as cq
from app.services.live import identity_carry_queries as icq
from app.services.live import session_queries as q
from app.services.live import sweeper_queries as sq
from app.services.live import voiceprint_event_queries as vq
from tests.fixtures.db_session_support import add_user
from tests.fixtures.seed_cache import Seed

pytestmark = pytest.mark.unit

ROWS = 3000


def _session_owners(session: Session, owner: User) -> list[int]:
    """``owner`` and nine more accounts: the sessions are spread over ten owners.

    With every session one user's, ``user_id`` filters nothing, ``ix_live_session_user_state``
    and ``ix_live_session_state_heartbeat`` cost the same for the per-user cap, and which one the
    planner takes depends on the statistics a shared stack happens to hold.
    """
    others = [
        User(
            email=f"plan-owner-{uuid_pkg.uuid4().hex[:10]}@example.com",
            full_name="Plan owner",
            hashed_password=owner.hashed_password,
            is_active=True,
            is_superuser=False,
            role="user",
        )
        for _ in range(9)
    ]
    session.add_all(others)
    session.flush()
    return [int(owner.id), *(int(u.id) for u in others)]


def _seed(conn: Connection) -> dict[str, Any]:
    """A live session already on the database (a stack that ran one), then 3,000 files, a live
    session for every tenth, and 20 checkpoints for each of the first 200 sessions."""
    with Session(bind=conn) as session:
        owner = add_user(session, kind="user")
        file_id = session.execute(
            text(
                "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
                "content_type, live) VALUES (gen_random_uuid(), :uid, 'already-live', "
                "'stack/live', 1, 'audio/wav', true) RETURNING id"
            ),
            {"uid": owner.id},
        ).scalar_one()
        session.execute(
            text(
                "INSERT INTO live_session (uuid, media_file_id, user_id, engine_id, state, "
                "language, engine_requested, engine_resolved) "
                "VALUES (gen_random_uuid(), :fid, :uid, 'e', 'ended', 'en', 'auto', 'parakeet')"
            ),
            {"fid": file_id, "uid": owner.id},
        )
        session.execute(
            text(
                "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
                "content_type, live) "
                "SELECT gen_random_uuid(), :uid, 'f' || n, 'plan/' || n, 1, 'audio/wav', "
                "n % 10 = 0 FROM generate_series(1, :n) n"
            ),
            {"uid": owner.id, "n": ROWS},
        )
        session.execute(
            text(
                "INSERT INTO live_session (uuid, media_file_id, user_id, engine_id, state, "
                "language, engine_requested, engine_resolved, last_heartbeat_at) "
                "SELECT gen_random_uuid(), m.id, (CAST(:owners AS integer[]))[1 + m.n % 10], "
                "'e', (ARRAY['ended','ended','ended','open','minted'])[1 + m.n % 5], 'en', "
                "'auto', 'parakeet', now() - (m.n % 500) * interval '1 second' "
                # Spread by the row's rank, never its id: every tenth file is live, so live ids
                # step by ten and ``id % 5`` was ONE state for all of them, whichever the id
                # sequence happened to reach (all 'ended' on one stack, no unfinished session).
                "FROM (SELECT id, row_number() OVER (ORDER BY id) AS n FROM media_file "
                "WHERE live AND storage_path LIKE 'plan/%') m"
            ),
            {"owners": _session_owners(session, owner)},
        )
        session.execute(
            text(
                "INSERT INTO live_session_checkpoint (live_session_id, seq, payload) "
                'SELECT s.id, n, \'{"duration_s": 1, "segments": []}\'::jsonb '
                "FROM (SELECT id FROM live_session ORDER BY id LIMIT 200) s, "
                "generate_series(1, 20) n"
            )
        )
        checkpointed = session.execute(
            text("SELECT id FROM live_session ORDER BY id LIMIT 1")
        ).scalar_one()
        user_id = int(owner.id)
        session.commit()
    return {"user": user_id, "checkpointed": checkpointed}


#: Built once per schema and recipe, copied per module (``fixtures/seed_cache.py``).
PLAN_SEED = Seed(_seed, sources=(add_user,))


def test_seeding_leaves_a_live_session_the_database_already_holds_alone(seed_session):
    """The seed adds a session for its own live files only; a stack that ran a live session
    already has a ``live_session`` for its file, and a second one violates the unique key."""
    own = seed_session.execute(
        text(
            "SELECT count(*) FROM live_session s JOIN media_file m ON m.id = s.media_file_id "
            "WHERE m.storage_path LIKE 'plan/%'"
        )
    ).scalar_one()

    assert own == ROWS // 10


def test_the_per_user_cap_uses_the_user_state_index(seed_session, seed_handle):
    plan = explain_last(
        seed_session,
        lambda: q.count_unfinished_sessions(seed_session, seed_handle["user"]),
        forced=True,
    )

    assert_index_used(plan, "ix_live_session_user_state")
    assert_no_seq_scan(plan, "live_session")


def test_a_session_by_its_public_id_uses_the_unique_index(seed_session):
    some = seed_session.execute(text("SELECT uuid FROM live_session LIMIT 1")).scalar_one()

    plan = explain_last(
        seed_session,
        lambda: q.get_session_by_uuid_in_states(seed_session, some, ("minted", "open", "ending")),
        forced=True,
    )

    assert_index_used(plan, "live_session_uuid_key")
    assert_no_seq_scan(plan, "live_session")


def test_the_owners_status_read_is_two_primary_lookups(seed_session, seed_handle):
    some = seed_session.execute(text("SELECT uuid FROM live_session LIMIT 1")).scalar_one()

    plan = explain_last(
        seed_session, lambda: q.get_status_row(seed_session, seed_handle["user"], some), forced=True
    )

    assert_index_used(plan, "live_session_uuid_key")
    assert_no_seq_scan(plan)


def test_the_sweeper_page_reads_one_state_in_heartbeat_order_from_the_index(seed_session):
    """The sweeper (lane L4-E) pages ``(last_heartbeat_at, id)`` of one state. The statement is
    written here, in the shape the plan fixes, so the index it needs is proven now and the
    sweeper cannot arrive to a table with the wrong index."""
    # At this table size the planner may prefer a scan of another index plus a Sort (it did: the
    # per-user index, filtered, then sorted). With sequential scans, bitmap scans and sorts all
    # priced out, only an index that yields (last_heartbeat_at, id) order is left to win, so the
    # plan names that index only if it serves the ORDER BY.
    seed_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    seed_session.execute(text("SET LOCAL enable_sort = off"))
    plan = explain_last(
        seed_session,
        lambda: seed_session.execute(
            text(
                "SELECT id FROM live_session WHERE state = 'open' "
                "AND (last_heartbeat_at, id) > (now() - interval '10 minutes', 0) "
                "ORDER BY last_heartbeat_at, id LIMIT 100"
            )
        ),
        forced=True,
    )

    assert_index_used(plan, "ix_live_session_state_heartbeat")
    assert_no_sort(plan)


def test_a_session_uuid_is_a_uuid_and_never_an_integer_key(seed_session, seed_handle):
    assert q.get_owned_session(seed_session, seed_handle["user"], "12345") is None
    assert q.get_owned_session(seed_session, seed_handle["user"], uuid_pkg.uuid4()) is None


def test_the_next_page_of_checkpoints_reads_the_unique_index_in_seq_order(
    seed_session, seed_handle
):
    # Twenty rows per session is below where the planner prefers an index scan over a bitmap
    # scan and a small sort; priced out, the plan names the index only if it yields seq order.
    seed_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    seed_session.execute(text("SET LOCAL enable_sort = off"))
    plan = explain_last(
        seed_session,
        lambda: cq.checkpoints_after(seed_session, seed_handle["checkpointed"], 5, 10),
        forced=True,
    )

    assert_index_used(plan, "uq_live_session_checkpoint_seq")
    assert_no_seq_scan(plan)
    assert_no_sort(plan)


def test_the_sweepers_page_is_read_from_the_state_heartbeat_index_without_a_sort(seed_session):
    from datetime import UTC
    from datetime import datetime

    cutoff = datetime(2100, 1, 1, tzinfo=UTC)
    after = (datetime(2000, 1, 1, tzinfo=UTC), 0)
    # Priced out as in the shape test above: the plan names the index only if it yields the
    # (last_heartbeat_at, id) order the keyset cursor needs.
    seed_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    seed_session.execute(text("SET LOCAL enable_sort = off"))

    plan = explain_last(
        seed_session, lambda: sq.stale_page(seed_session, "open", cutoff, after, 25), forced=True
    )

    assert_index_used(plan, "ix_live_session_state_heartbeat")
    assert_no_seq_scan(plan)
    assert_no_sort(plan)


def test_the_assembly_target_is_read_through_the_unique_session_uuid_index(seed_session):
    some = seed_session.execute(text("SELECT uuid FROM live_session LIMIT 1")).scalar_one()

    plan = explain_last(seed_session, lambda: aq.assembly_target(seed_session, some), forced=True)

    assert_index_used(plan, "live_session_uuid_key")
    assert_no_seq_scan(plan, "live_session")


def test_the_kept_parts_check_reads_the_media_file_uuid_index_and_the_session_unique_index(
    seed_session,
):
    asked = [r[0] for r in seed_session.execute(text("SELECT uuid FROM media_file LIMIT 50")).all()]

    plan = explain_last(
        seed_session, lambda: sq.kept_parts_file_uuids(seed_session, asked), forced=True
    )

    assert_no_seq_scan(plan, "media_file")
    assert_no_seq_scan(plan, "live_session")


def test_the_pending_assembly_lookup_reads_the_unique_uuid_and_session_indexes(seed_session):
    asked = [r[0] for r in seed_session.execute(text("SELECT uuid FROM media_file LIMIT 50")).all()]

    plan = explain_last(
        seed_session, lambda: aq.pending_assemblies(seed_session, asked), forced=True
    )

    assert_no_seq_scan(plan, "media_file")
    assert_no_seq_scan(plan, "live_session")


def test_a_files_own_session_is_read_through_the_unique_media_file_index(seed_session, seed_handle):
    file_id = seed_session.execute(
        text("SELECT media_file_id FROM live_session LIMIT 1")
    ).scalar_one()

    plan = explain_last(
        seed_session,
        lambda: q.get_owned_session_of_file(seed_session, seed_handle["user"], file_id),
        forced=True,
    )

    assert_no_seq_scan(plan, "live_session")


def _live_calls(db: Session, user_id: int) -> dict[str, Callable[[], object]]:
    """Every repository statement of the live domain that has no plan test of its own, by name."""
    sid, suuid, fid = db.execute(
        text("SELECT id, uuid, media_file_id FROM live_session WHERE state = 'open' LIMIT 1")
    ).one()
    now = datetime.now(UTC)
    before = q.RecordingBefore(None, "", 1, "audio/wav", None, None)
    return {
        "lock_user_for_session_creation": lambda: q.lock_user_for_session_creation(db, user_id),
        "file_uuid_of": lambda: q.file_uuid_of(db, fid),
        "mark_open": lambda: q.mark_open(db, suuid, now),
        "mark_ending": lambda: q.mark_ending(db, suuid, "client"),
        "organization_uuid_of": lambda: q.organization_uuid_of(db, 1),
        "lock_session_by_uuid": lambda: q.lock_session_by_uuid(db, suuid),
        "get_file": lambda: q.get_file(db, fid),
        "get_file_for_update": lambda: q.get_file_for_update(db, fid),
        "revert_attached": lambda: q.revert_attached(db, sid, fid, "ended", before),
        "reopen_for_retry": lambda: q.reopen_for_retry(db, suuid),
        "delete_checkpoints": lambda: q.delete_checkpoints(db, sid),
        "store_archive": lambda: q.store_archive(db, sid, "live/x/audio.wav", 1, "0" * 64),
        "store_segments_report": lambda: q.store_segments_report(db, sid, {"layout": "segments"}),
        "insert_checkpoint": lambda: cq.insert_checkpoint(db, sid, 10_000, {"segments": []}),
        "record_progress": lambda: cq.record_progress(db, suuid, 10_000, None),
        "last_checkpoint": lambda: cq.last_checkpoint(db, sid),
        "attach_assembled": lambda: aq.attach_assembled(
            db, fid, "live/x/audio.flac", 1, "audio/flac"
        ),
        "mark_file_failed": lambda: aq.mark_file_failed(db, fid, "failed", "unknown"),
        "merge_archive": lambda: aq.merge_archive(db, sid, {"a": 1}),
        "merge_archive_many": lambda: aq.merge_archive_many(db, [sid], {"a": 1}),
        "lock_if_stale": lambda: sq.lock_if_stale(db, sid, "open", now),
        "claim_for_discard": lambda: sq.claim_for_discard(db, sid, "open", now),
        "claim_unopened": lambda: sq.claim_unopened(db, suuid),
        "release_claim": lambda: sq.release_claim(db, sid, "open"),
        "any_media_file": lambda: sq.any_media_file(db),
        "file_is_live": lambda: icq.file_is_live(db, fid),
        "speakers_by_ids": lambda: icq.speakers_by_ids(db, [1, 2, 3]),
        "get_speaker": lambda: icq.get_speaker(db, 1),
        "profile_exists": lambda: icq.profile_exists(db, 1),
        "delete_speakers": lambda: icq.delete_speakers(db, [1, 2, 3]),
        "user_uuid": lambda: vq.user_uuid(db, user_id),
        "organization_uuid": lambda: vq.organization_uuid(db, 1),
    }


_LIVE_CASES = [
    "lock_user_for_session_creation",
    "file_uuid_of",
    "mark_open",
    "mark_ending",
    "organization_uuid_of",
    "lock_session_by_uuid",
    "get_file",
    "get_file_for_update",
    "revert_attached",
    "reopen_for_retry",
    "delete_checkpoints",
    "store_archive",
    "store_segments_report",
    "insert_checkpoint",
    "record_progress",
    "last_checkpoint",
    "attach_assembled",
    "mark_file_failed",
    "merge_archive",
    "merge_archive_many",
    "lock_if_stale",
    "claim_for_discard",
    "claim_unopened",
    "release_claim",
    "any_media_file",
    "file_is_live",
    "speakers_by_ids",
    "get_speaker",
    "profile_exists",
    "delete_speakers",
    "user_uuid",
    "organization_uuid",
]


@pytest.mark.parametrize("name", _LIVE_CASES)
def test_each_live_statement_reads_an_index_never_a_table_scan(seed_session, seed_handle, name):
    calls = _live_calls(seed_session, seed_handle["user"])
    assert set(calls) == set(_LIVE_CASES)

    def run() -> None:
        with contextlib.suppress(NoResultFound):
            calls[name]()

    statements = capture(seed_session, run)
    assert statements, f"{name} issued no statement"
    for statement in statements:
        assert_no_seq_scan(app_explain(seed_session, statement, forced=True))
