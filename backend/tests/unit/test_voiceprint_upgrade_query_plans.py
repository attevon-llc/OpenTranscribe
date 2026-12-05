"""The voiceprint upgrade's queries use their indexes, at 20,000 items and 2,000 reviews.

Each repository call is captured WITH its parameters, then EXPLAINed under
``enable_seqscan = off`` (precedent: ``tests/query_plan.py``): a plan that still reads one of the
three tables sequentially has no usable index for that query. Needs Postgres
(``scripts/run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy import text

from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository import worker_reads as reads
from app.services.voiceprint_upgrade.vocab import CsvKind
from app.services.voiceprint_upgrade.vocab import LegacyKind

pytestmark = pytest.mark.unit

_FILES = 2000
_SPEAKERS_PER_FILE = 10
_TABLES = ("voiceprint_upgrade_item", "speaker_identity_review", "voiceprint_upgrade_run")


def _plans(db, call: Callable[[], Any]) -> list[tuple[str, str]]:
    """``[(sql, plan)]`` for every statement ``call`` issues through ``db.execute``."""
    captured: list[tuple[Any, Any]] = []
    real = db.execute

    def spy(stmt, params=None, *a, **k):
        captured.append((stmt, params))
        return real(stmt, params, *a, **k)

    db.execute = spy
    try:
        call()
    finally:
        del db.execute
    assert captured, "the repository function issued no statement"
    db.execute(text("SET LOCAL enable_seqscan = off"))
    out = []
    for stmt, params in captured:
        sql = str(stmt)
        plan = "\n".join(r[0] for r in db.execute(text("EXPLAIN " + sql), params))
        out.append((sql, plan))
    return out


def _plan_of(db, call: Callable[[], Any], contains: str) -> str:
    """The plan of the one statement of ``call`` whose SQL contains ``contains``."""
    hits = [plan for sql, plan in _plans(db, call) if contains in sql]
    assert len(hits) == 1, f"expected one statement containing {contains!r}, got {len(hits)}"
    return hits[0]


def _no_seq_scan(plan: str) -> None:
    for table in _TABLES:
        assert f"Seq Scan on {table}" not in plan, plan


@pytest.fixture
def seeded(db_session, normal_user):
    """One open run with 20,000 items over 2,000 files and 2,000 reviews, all analysed."""
    uid = normal_user.id
    org = db_session.execute(
        text(
            "INSERT INTO organization (uuid, name) VALUES (gen_random_uuid(), 'plan-org') RETURNING id"
        )
    ).scalar_one()
    db_session.execute(
        text(
            "INSERT INTO media_file (user_id, filename, storage_path, file_size, content_type, "
            "status) SELECT :u, 'p' || n || '.wav', 'plan/' || n, 1, 'audio/wav', 'completed' "
            "FROM generate_series(1, :files) n"
        ),
        {"u": uid, "files": _FILES},
    )
    first_file = db_session.execute(
        text("SELECT min(id) FROM media_file WHERE storage_path LIKE 'plan/%' AND user_id = :u"),
        {"u": uid},
    ).scalar_one()
    db_session.execute(
        text(
            "INSERT INTO speaker (user_id, media_file_id, name) "
            "SELECT :u, f.id, 'S' || s FROM media_file f, generate_series(1, :per) s "
            "WHERE f.user_id = :u AND f.storage_path LIKE 'plan/%'"
        ),
        {"u": uid, "per": _SPEAKERS_PER_FILE},
    )
    run, _ = repo.create_run_if_absent(db_session, LegacyKind.V4, "speakers_v4")
    db_session.execute(
        text(
            "INSERT INTO voiceprint_upgrade_item (run_id, speaker_id, media_file_id, phase, "
            "file_order, status) SELECT :run, sp.id, sp.media_file_id, 1 + sp.media_file_id % 3, "
            "-sp.media_file_id, CASE WHEN sp.id % 7 = 0 THEN 'skipped_privacy' "
            "WHEN sp.id % 5 = 0 THEN 'done' ELSE 'pending' END "
            "FROM speaker sp WHERE sp.user_id = :u AND sp.media_file_id >= :first"
        ),
        {"run": run.id, "u": uid, "first": first_file},
    )
    db_session.execute(
        text(
            "INSERT INTO speaker_identity_review (uuid, run_id, speaker_id, media_file_id, "
            "owner_user_id, organization_id, reason, created_at) "
            "SELECT gen_random_uuid(), :run, sp.id, sp.media_file_id, :u, "
            "CASE WHEN sp.id % 2 = 0 THEN :org END, 'low_confidence', "
            "now() - sp.id * interval '1 second' FROM (SELECT * FROM speaker WHERE user_id = :u "
            "ORDER BY id LIMIT 2000) sp"
        ),
        {"run": run.id, "u": uid, "org": org},
    )
    # The joined tables too: without statistics the planner thinks ``speaker`` has one row and
    # drives the join from it, which says nothing about the production plan.
    for table in (*_TABLES, "speaker", "media_file"):
        db_session.execute(text(f"ANALYZE {table}"))
    return {"run": run, "user": uid, "org": org, "first_file": first_file}


def test_claim_next_file_walks_the_cursor_index(db_session, seeded):
    # A cursor in the middle of the phase's pending files, read from the data, so the claim finds
    # a file after it and issues exactly two statements (no wrap-around).
    middle = db_session.execute(
        text(
            "SELECT file_order FROM voiceprint_upgrade_item WHERE run_id = :r AND phase = 1 "
            "AND status = 'pending' ORDER BY file_order OFFSET 100 LIMIT 1"
        ),
        {"r": seeded["run"].id},
    ).scalar_one()
    cursor = repo.Cursor(1, middle, 0)
    plans = _plans(
        db_session, lambda: repo.claim_next_file(db_session, seeded["run"].id, 1, cursor)
    )
    assert len(plans) == 2, "the claim wrapped around: the cursor was past the last file"
    first, second = plans[0][1], plans[1][1]
    assert "ix_voiceprint_upgrade_item_cursor" in first, first
    assert "Sort" not in first, "the index yields (file_order, speaker_id) order\n" + first
    _no_seq_scan(first)
    assert "ix_voiceprint_upgrade_item_media_file" in second, second
    _no_seq_scan(second)


def test_the_first_claim_of_a_phase_uses_the_same_index(db_session, seeded):
    plans = _plans(db_session, lambda: repo.claim_next_file(db_session, seeded["run"].id, 2))
    assert "ix_voiceprint_upgrade_item_cursor" in plans[0][1], plans[0][1]
    _no_seq_scan(plans[0][1])


def test_claim_returns_a_whole_file_newest_first(db_session, seeded):
    claim = repo.claim_next_file(db_session, seeded["run"].id, 1)
    assert claim is not None and claim.items, "control: the seed has pending phase-1 items"
    newest_phase_1 = db_session.execute(
        text(
            "SELECT max(media_file_id) FROM voiceprint_upgrade_item "
            "WHERE run_id = :r AND status = 'pending' AND phase = 1"
        ),
        {"r": seeded["run"].id},
    ).scalar_one()
    assert claim.media_file_id == newest_phase_1
    assert claim.cursor.file_order == -newest_phase_1
    after = repo.claim_next_file(db_session, seeded["run"].id, 1, claim.cursor)
    assert after is not None and after.media_file_id < claim.media_file_id and not after.wrapped


def test_list_reviews_owner_scope_uses_the_owner_index(db_session, seeded):
    cursor = repo.ReviewCursor(datetime.now(UTC), 10**9)
    scope = repo.ReviewScope(owner_user_id=seeded["user"])
    plan = _plan_of(
        db_session, lambda: repo.list_reviews(db_session, scope, cursor, 50), "r.owner_user_id"
    )
    assert "ix_speaker_identity_review_owner_open" in plan, plan
    assert "Sort" not in plan, plan
    _no_seq_scan(plan)


def test_list_reviews_org_scope_uses_the_org_index(db_session, seeded):
    scope = repo.ReviewScope(organization_ids=(seeded["org"],))
    plan = _plan_of(db_session, lambda: repo.list_reviews(db_session, scope), "r.organization_id")
    assert "ix_speaker_identity_review_org_open" in plan, plan
    assert "Sort" not in plan, plan
    _no_seq_scan(plan)


def test_list_reviews_pages_without_overlap(db_session, seeded):
    scope = repo.ReviewScope(owner_user_id=seeded["user"], organization_ids=(seeded["org"],))
    first = repo.list_reviews(db_session, scope, None, 100)
    assert len(first) == 100
    last = first[-1]
    second = repo.list_reviews(db_session, scope, repo.ReviewCursor(last.created_at, last.id), 100)
    assert len(second) == 100
    assert not {r.id for r in first} & {r.id for r in second}
    assert [r.created_at for r in first + second] == sorted(
        (r.created_at for r in first + second), reverse=True
    )


@pytest.mark.parametrize(
    ("kind", "marker"),
    [
        (CsvKind.SKIPPED, "voiceprint_upgrade_item i"),
        (CsvKind.REVIEW, "speaker_identity_review r"),
    ],
)
def test_the_csv_page_is_an_index_keyset_scan(db_session, seeded, kind, marker):
    """Keyset on the key, no sort, no sequential scan.

    Which index serves it is the planner's choice at this size (the run holds every row, so
    ``(run_id, key)`` and the key's own index cost the same); the migration documents
    ``uq_voiceprint_upgrade_item_run_speaker`` and ``ix_speaker_identity_review_run`` for a table
    that holds several runs.
    """
    plan = _plan_of(
        db_session, lambda: repo.review_csv_page(db_session, seeded["run"].id, kind, 0, 100), marker
    )
    assert "Sort" not in plan, plan
    _no_seq_scan(plan)


def test_the_csv_pages_walk_the_whole_set_once(db_session, seeded):
    seen: list[str] = []
    after = None
    for _ in range(100):
        page = repo.review_csv_page(db_session, seeded["run"].id, CsvKind.REVIEW, after, 500)
        seen += [row.speaker_uuid for row in page.rows]
        after = page.next_after
        if after is None:
            break
    assert len(seen) == len(set(seen)) == 2000


def test_profiles_and_clusters_to_rebuild_are_keyset_probes(db_session, seeded):
    plan = _plan_of(
        db_session,
        lambda: repo.profiles_to_rebuild(db_session, seeded["run"].id, 2, 0, 50),
        "speaker_profile p",
    )
    assert "Seq Scan on voiceprint_upgrade_item" not in plan, plan
    plan = _plan_of(
        db_session,
        lambda: repo.clusters_to_rebuild(db_session, seeded["run"].id, 0, 50),
        "speaker_cluster c",
    )
    assert "Seq Scan on voiceprint_upgrade_item" not in plan, plan


@pytest.mark.parametrize("which", ["machine", "human"])
def test_the_rematch_scans_probe_the_items_by_index(db_session, seeded, which):
    fn = repo.machine_identity_speakers if which == "machine" else repo.human_linked_speakers
    plan = _plan_of(
        db_session, lambda: fn(db_session, seeded["run"].id, 0, 200), "voiceprint_upgrade_item i"
    )
    # Driven from ``speaker`` here (the seed names no identity, so the planner expects one such
    # speaker) and probing the item by index; never a scan of the items.
    assert "Index Scan using ix_voiceprint_upgrade_item_" in plan or (
        "Index Scan using uq_voiceprint_upgrade_item_run_speaker" in plan
    ), plan
    _no_seq_scan(plan)


def test_done_since_uses_the_partial_index(db_session, seeded):
    plan = _plan_of(
        db_session,
        lambda: repo.done_since(db_session, seeded["run"].id, datetime(2000, 1, 1, tzinfo=UTC)),
        "status = 'done'",
    )
    assert "ix_voiceprint_upgrade_item_done_recent" in plan, plan


def test_a_speaker_delete_does_not_scan_the_items(db_session, seeded):
    """The ON DELETE CASCADE needs ix_voiceprint_upgrade_item_speaker / ..._media_file."""
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    for table, column in (
        ("voiceprint_upgrade_item", "speaker_id"),
        ("voiceprint_upgrade_item", "media_file_id"),
        ("speaker_identity_review", "speaker_id"),
        ("speaker_identity_review", "media_file_id"),
    ):
        plan = "\n".join(
            r[0]
            for r in db_session.execute(
                text(f"EXPLAIN SELECT 1 FROM {table} WHERE {column} = :v"), {"v": 1}
            )
        )
        assert f"Seq Scan on {table}" not in plan, plan


def _page_inserts(db, run_id: int, ids: list[int]) -> int:
    statements: list[str] = []

    def count(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", count)
    try:
        repo.insert_items_page(db, run_id, ids)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", count)
    return sum("INSERT INTO voiceprint_upgrade_item" in s for s in statements)


def test_insert_items_page_is_one_statement_whatever_the_page_size(db_session, seeded):
    # Every seeded speaker already has an item, so close that run and use a second one.
    db_session.execute(
        text("UPDATE voiceprint_upgrade_run SET state = 'complete' WHERE id = :r"),
        {"r": seeded["run"].id},
    )
    second, created = repo.create_run_if_absent(db_session, LegacyKind.V3, "speakers_v3")
    assert created
    page = [
        r[0]
        for r in db_session.execute(
            text("SELECT id FROM speaker WHERE user_id = :u ORDER BY id LIMIT 5000"),
            {"u": seeded["user"]},
        )
    ]
    assert len(page) == 5000, "control: a big page"
    assert _page_inserts(db_session, second.id, page) == 1
    assert _page_inserts(db_session, second.id, page[:3]) == 1
    counts = db_session.execute(
        text("SELECT count(*) FROM voiceprint_upgrade_item WHERE run_id = :r"), {"r": second.id}
    ).scalar_one()
    assert counts == 5000


# --- the migration worker's own reads (LE-B) ------------------------------------------------

_WORKER_TABLES = (
    "voiceprint_upgrade_item",
    "speaker",
    "media_file",
    "transcript_segment",
    "speaker_profile",
)


def _worker_indexed(db, call) -> list[str]:
    plans = [plan for _, plan in _plans(db, call)]
    for plan in plans:
        for table in _WORKER_TABLES:
            assert f"Seq Scan on {table}" not in plan, plan
    return plans


def _some_speakers(db, seeded, n: int = 20) -> tuple[int, list[int]]:
    rows = db.execute(
        text("SELECT media_file_id, id FROM speaker WHERE media_file_id = :f ORDER BY id LIMIT :n"),
        {"f": seeded["first_file"], "n": n},
    ).all()
    return int(rows[0][0]), [int(r[1]) for r in rows]


def test_the_file_step_reads_are_index_lookups(db_session, seeded):
    file_id, speakers = _some_speakers(db_session, seeded)
    db_session.execute(text("ANALYZE transcript_segment"))
    calls = {
        "file_snapshot": lambda: reads.file_snapshot(db_session, file_id),
        "speaker_rows": lambda: reads.speaker_rows(db_session, speakers),
        "speaker_segments": lambda: reads.speaker_segments(db_session, file_id, speakers),
        "linked_profiles": lambda: reads.linked_profiles(db_session, speakers),
    }
    plans = {name: _worker_indexed(db_session, call) for name, call in calls.items()}
    assert all(len(p) == 1 for p in plans.values()), "each read is ONE statement"
    assert all("Index" in p[0] for p in plans.values()), plans


def test_the_keyset_walks_are_index_scans(db_session, seeded):
    (plan,) = _worker_indexed(
        db_session, lambda: reads.done_speakers(db_session, seeded["run"].id, 0, 500)
    )
    assert "Index Scan using" in plan and "on voiceprint_upgrade_item" in plan, plan
    (plan,) = _worker_indexed(db_session, lambda: reads.profiles_page(db_session, 0, 500))
    assert "Index Scan" in plan, plan


def test_the_profile_uuid_lookup_uses_the_primary_key(db_session, seeded):
    (profiles,) = _worker_indexed(db_session, lambda: reads.profile_uuids(db_session, [1, 2, 3]))
    assert "Index" in profiles, profiles


def _core_plans(db, call) -> list[str]:
    """Plans of the SQLAlchemy Core statements ``call`` issues (binds rendered as literals)."""
    from sqlalchemy.dialects import postgresql

    captured: list = []
    real = db.execute

    def spy(stmt, *a, **k):
        captured.append(stmt)
        return real(stmt, *a, **k)

    db.execute = spy
    try:
        call()
    finally:
        del db.execute
    db.execute(text("SET LOCAL enable_seqscan = off"))
    sqls = [
        str(s.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        for s in captured
    ]
    return ["\n".join(r[0] for r in db.execute(text("EXPLAIN " + sql))) for sql in sqls]


def test_the_held_voice_scans_use_indexes(db_session, seeded):
    from app.services.voiceprint_upgrade.repository import holds

    db_session.execute(
        text("UPDATE media_file SET legal_hold = true WHERE id = :f"), {"f": seeded["first_file"]}
    )
    db_session.execute(text("ANALYZE media_file"))
    assert holds.held_items_page(db_session, seeded["run"].id, 0, 500), "control: a held item"
    calls = {
        "items": lambda: holds.held_items_page(db_session, seeded["run"].id, 0, 500),
        "profiles": lambda: holds.held_profiles_page(db_session, 0, 500),
        "profile_ids": lambda: holds.held_profile_ids(db_session, [1, 2, 3]),
        "clusters": lambda: holds.held_clusters_page(db_session, 0, 500),
    }
    plans = {name: _core_plans(db_session, call) for name, call in calls.items()}
    assert all(len(p) == 1 for p in plans.values()), plans
    for (plan,) in plans.values():
        for table in (
            "voiceprint_upgrade_item",
            "speaker",
            "speaker_profile",
            "speaker_cluster",
            "speaker_cluster_member",
        ):
            assert f"Seq Scan on {table}\n" not in plan + "\n", plan
            assert f"Seq Scan on {table} " not in plan, plan


def test_the_catchup_selection_walks_the_speaker_key(db_session, seeded):
    from app.services.voiceprint_upgrade.repository.catchup import catchup_speakers

    since = datetime(2000, 1, 1, tzinfo=UTC)
    assert catchup_speakers(db_session, since, 0, 10), "control: the seed has untouched speakers"
    (plan,) = _core_plans(db_session, lambda: catchup_speakers(db_session, since, 0, 200))
    assert "Index Scan using speaker_pkey on speaker" in plan, plan
    for table in ("speaker", "media_file", "speaker_identity_event", "speaker_profile_blacklist"):
        assert f"Seq Scan on {table} " not in plan, plan
