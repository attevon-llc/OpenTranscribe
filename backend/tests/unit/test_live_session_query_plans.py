"""The live session queries use their indexes (issue #69). Needs Postgres.

Each repository call is captured, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads ``live_session`` sequentially has no usable
index for that query. The table is seeded so the planner has more than one page to weigh.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_no_sort
from app_plan import explain_last
from sqlalchemy import text

from app.models.user import User
from app.services.live import assembly_queries as aq
from app.services.live import checkpoint_queries as cq
from app.services.live import session_queries as q
from app.services.live import sweeper_queries as sq

pytestmark = pytest.mark.unit

ROWS = 3000


@pytest.fixture
def stack_live_session(db_session, normal_user):
    """A live session that was already on the database before the test (a stack that ran one)."""
    file_id = db_session.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, content_type, live) "
            "VALUES (gen_random_uuid(), :uid, 'already-live', 'stack/live', 1, 'audio/wav', true) "
            "RETURNING id"
        ),
        {"uid": normal_user.id},
    ).scalar_one()
    db_session.execute(
        text(
            "INSERT INTO live_session (uuid, media_file_id, user_id, engine_id, state, language, "
            "engine_requested, engine_resolved) "
            "VALUES (gen_random_uuid(), :fid, :uid, 'e', 'ended', 'en', 'auto', 'parakeet')"
        ),
        {"fid": file_id, "uid": normal_user.id},
    )


def _session_owners(db_session, normal_user) -> list[int]:
    """``normal_user`` and nine more accounts: the sessions are spread over ten owners.

    With every session one user's, ``user_id`` filters nothing, ``ix_live_session_user_state``
    and ``ix_live_session_state_heartbeat`` cost the same for the per-user cap, and which one the
    planner takes depends on the statistics a shared stack happens to hold.
    """
    others = [
        User(
            email=f"plan-owner-{uuid_pkg.uuid4().hex[:10]}@example.com",
            full_name="Plan owner",
            hashed_password=normal_user.hashed_password,
            is_active=True,
            is_superuser=False,
            role="user",
        )
        for _ in range(9)
    ]
    db_session.add_all(others)
    db_session.flush()
    return [int(normal_user.id), *(int(u.id) for u in others)]


@pytest.fixture
def seeded(db_session, normal_user):
    db_session.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, content_type, live) "
            "SELECT gen_random_uuid(), :uid, 'f' || n, 'plan/' || n, 1, 'audio/wav', n % 10 = 0 "
            "FROM generate_series(1, :n) n"
        ),
        {"uid": normal_user.id, "n": ROWS},
    )
    db_session.execute(
        text(
            "INSERT INTO live_session (uuid, media_file_id, user_id, engine_id, state, language, "
            "engine_requested, engine_resolved, last_heartbeat_at) "
            "SELECT gen_random_uuid(), m.id, (CAST(:owners AS integer[]))[1 + m.n % 10], 'e', "
            "(ARRAY['ended','ended','ended','open','minted'])[1 + m.n % 5], 'en', 'auto', "
            "'parakeet', now() - (m.n % 500) * interval '1 second' "
            # Spread by the row's rank, never its id: every tenth file is live, so live ids step
            # by ten and ``id % 5`` was ONE state for all of them, whichever the id sequence
            # happened to reach (all 'ended' on one stack, no unfinished session to count).
            "FROM (SELECT id, row_number() OVER (ORDER BY id) AS n FROM media_file "
            "WHERE live AND storage_path LIKE 'plan/%') m"
        ),
        {"owners": _session_owners(db_session, normal_user)},
    )
    db_session.execute(text("ANALYZE live_session"))
    db_session.execute(text("ANALYZE media_file"))
    return normal_user


def test_seeding_leaves_a_live_session_the_database_already_holds_alone(
    db_session, stack_live_session, seeded
):
    """The seed adds a session for its own live files only; a stack that ran a live session
    already has a ``live_session`` for its file, and a second one violates the unique key."""
    own = db_session.execute(
        text(
            "SELECT count(*) FROM live_session s JOIN media_file m ON m.id = s.media_file_id "
            "WHERE m.storage_path LIKE 'plan/%'"
        )
    ).scalar_one()

    assert own == ROWS // 10


def test_the_per_user_cap_uses_the_user_state_index(db_session, seeded):
    plan = explain_last(
        db_session, lambda: q.count_unfinished_sessions(db_session, seeded.id), forced=True
    )

    assert_index_used(plan, "ix_live_session_user_state")
    assert_no_seq_scan(plan, "live_session")


def test_a_session_by_its_public_id_uses_the_unique_index(db_session, seeded):
    some = db_session.execute(text("SELECT uuid FROM live_session LIMIT 1")).scalar_one()

    plan = explain_last(
        db_session,
        lambda: q.get_session_by_uuid_in_states(db_session, some, ("minted", "open", "ending")),
        forced=True,
    )

    assert_index_used(plan, "live_session_uuid_key")
    assert_no_seq_scan(plan, "live_session")


def test_the_owners_status_read_is_two_primary_lookups(db_session, seeded):
    some = db_session.execute(text("SELECT uuid FROM live_session LIMIT 1")).scalar_one()

    plan = explain_last(
        db_session, lambda: q.get_status_row(db_session, seeded.id, some), forced=True
    )

    assert_index_used(plan, "live_session_uuid_key")
    assert_no_seq_scan(plan)


def test_the_sweeper_page_reads_one_state_in_heartbeat_order_from_the_index(db_session, seeded):
    """The sweeper (lane L4-E) pages ``(last_heartbeat_at, id)`` of one state. The statement is
    written here, in the shape the plan fixes, so the index it needs is proven now and the
    sweeper cannot arrive to a table with the wrong index."""
    # At this table size the planner may prefer a scan of another index plus a Sort (it did: the
    # per-user index, filtered, then sorted). With sequential scans, bitmap scans and sorts all
    # priced out, only an index that yields (last_heartbeat_at, id) order is left to win, so the
    # plan names that index only if it serves the ORDER BY.
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    db_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    db_session.execute(text("SET LOCAL enable_sort = off"))
    plan = "\n".join(
        row[0]
        for row in db_session.execute(
            text(
                "EXPLAIN SELECT id FROM live_session WHERE state = 'open' "
                "AND (last_heartbeat_at, id) > (now() - interval '10 minutes', 0) "
                "ORDER BY last_heartbeat_at, id LIMIT 100"
            )
        )
    )

    assert_index_used(plan, "ix_live_session_state_heartbeat")
    assert_no_sort(plan)


def test_a_session_uuid_is_a_uuid_and_never_an_integer_key(db_session, seeded):
    assert q.get_owned_session(db_session, seeded.id, "12345") is None
    assert q.get_owned_session(db_session, seeded.id, uuid_pkg.uuid4()) is None


@pytest.fixture
def checkpointed(db_session, seeded):
    """One session with many checkpoints among others', so the planner has a choice."""
    db_session.execute(
        text(
            "INSERT INTO live_session_checkpoint (live_session_id, seq, payload) "
            'SELECT s.id, n, \'{"duration_s": 1, "segments": []}\'::jsonb '
            "FROM (SELECT id FROM live_session ORDER BY id LIMIT 200) s, generate_series(1, 20) n"
        )
    )
    db_session.execute(text("ANALYZE live_session_checkpoint"))
    return db_session.execute(text("SELECT id FROM live_session ORDER BY id LIMIT 1")).scalar_one()


def test_the_next_page_of_checkpoints_reads_the_unique_index_in_seq_order(db_session, checkpointed):
    # Twenty rows per session is below where the planner prefers an index scan over a bitmap
    # scan and a small sort; priced out, the plan names the index only if it yields seq order.
    db_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    db_session.execute(text("SET LOCAL enable_sort = off"))
    plan = explain_last(
        db_session, lambda: cq.checkpoints_after(db_session, checkpointed, 5, 10), forced=True
    )

    assert_index_used(plan, "uq_live_session_checkpoint_seq")
    assert_no_seq_scan(plan)
    assert_no_sort(plan)


def test_the_sweepers_page_is_read_from_the_state_heartbeat_index_without_a_sort(
    db_session, seeded
):
    from datetime import UTC
    from datetime import datetime

    cutoff = datetime(2100, 1, 1, tzinfo=UTC)
    after = (datetime(2000, 1, 1, tzinfo=UTC), 0)
    # Priced out as in the shape test above: the plan names the index only if it yields the
    # (last_heartbeat_at, id) order the keyset cursor needs.
    db_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    db_session.execute(text("SET LOCAL enable_sort = off"))

    plan = explain_last(
        db_session, lambda: sq.stale_page(db_session, "open", cutoff, after, 25), forced=True
    )

    assert_index_used(plan, "ix_live_session_state_heartbeat")
    assert_no_seq_scan(plan)
    assert_no_sort(plan)


def test_the_assembly_target_is_read_through_the_unique_session_uuid_index(db_session, seeded):
    some = db_session.execute(text("SELECT uuid FROM live_session LIMIT 1")).scalar_one()

    plan = explain_last(db_session, lambda: aq.assembly_target(db_session, some), forced=True)

    assert_index_used(plan, "live_session_uuid_key")
    assert_no_seq_scan(plan, "live_session")


def test_the_kept_parts_check_reads_the_media_file_uuid_index_and_the_session_unique_index(
    db_session, seeded
):
    asked = [r[0] for r in db_session.execute(text("SELECT uuid FROM media_file LIMIT 50")).all()]

    plan = explain_last(
        db_session, lambda: sq.kept_parts_file_uuids(db_session, asked), forced=True
    )

    assert_no_seq_scan(plan, "media_file")
    assert_no_seq_scan(plan, "live_session")


def test_the_pending_assembly_lookup_reads_the_unique_uuid_and_session_indexes(db_session, seeded):
    asked = [r[0] for r in db_session.execute(text("SELECT uuid FROM media_file LIMIT 50")).all()]

    plan = explain_last(db_session, lambda: aq.pending_assemblies(db_session, asked), forced=True)

    assert_no_seq_scan(plan, "media_file")
    assert_no_seq_scan(plan, "live_session")


def test_a_files_own_session_is_read_through_the_unique_media_file_index(db_session, seeded):
    file_id = db_session.execute(
        text("SELECT media_file_id FROM live_session LIMIT 1")
    ).scalar_one()

    plan = explain_last(
        db_session, lambda: q.get_owned_session_of_file(db_session, seeded.id, file_id), forced=True
    )

    assert_no_seq_scan(plan, "live_session")
