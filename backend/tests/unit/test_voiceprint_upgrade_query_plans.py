"""The voiceprint upgrade's queries use their indexes, at 20,000 items and 2,000 reviews.

Each repository call is captured WITH its parameters, then EXPLAINed under
``enable_seqscan = off`` (``tests/app_plan.py``): a plan that still reads one of the
three tables sequentially has no usable index for that query. The world is built once into a
cached template (``PLAN_SEED``, ``fixtures/seed_cache.py``) and each module runs on its own copy;
every test is rolled back. Needs Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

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
from app_plan import index_scans
from app_plan import render
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository import review_display
from app.services.voiceprint_upgrade.repository import worker_reads as reads
from app.services.voiceprint_upgrade.repository._common import rows_changed
from app.services.voiceprint_upgrade.vocab import CsvKind
from app.services.voiceprint_upgrade.vocab import ItemStatus
from app.services.voiceprint_upgrade.vocab import LegacyKind
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import ReviewReason
from app.services.voiceprint_upgrade.vocab import ReviewResolution
from app.services.voiceprint_upgrade.vocab import RunState
from tests.fixtures.db_session_support import add_user
from tests.fixtures.query_budget import count_statements
from tests.fixtures.seed_cache import Seed

pytestmark = pytest.mark.unit

_FILES = 2000
_SPEAKERS_PER_FILE = 10
_TABLES = ("voiceprint_upgrade_item", "speaker_identity_review", "voiceprint_upgrade_run")


def _plans(db, call: Callable[[], Any]) -> list[tuple[str, dict[str, Any]]]:
    """``[(sql, plan)]`` for every statement ``call`` issues, under ``enable_seqscan = off``."""
    captured = capture(db, call)
    assert captured, "the repository function issued no statement"
    return [(c.statement, app_explain(db, c, forced=True)) for c in captured]


def _plan_of(db, call: Callable[[], Any], contains: str) -> dict[str, Any]:
    """The plan of the one statement of ``call`` whose SQL contains ``contains``."""
    hits = [plan for sql, plan in _plans(db, call) if contains in sql]
    assert len(hits) == 1, f"expected one statement containing {contains!r}, got {len(hits)}"
    return hits[0]


def _seed(conn: Connection) -> dict[str, Any]:
    """One open run with 20,000 items over 2,000 files and 2,000 reviews.

    The joined tables are analysed too (the cache runs ``VACUUM (ANALYZE)`` on every table the
    recipe filled): without statistics the planner thinks ``speaker`` has one row and drives the
    join from it, which says nothing about the production plan.
    """
    with Session(bind=conn) as session:
        uid = add_user(session, kind="user").id
        org = session.execute(
            text(
                "INSERT INTO organization (uuid, name) VALUES (gen_random_uuid(), 'plan-org') "
                "RETURNING id"
            )
        ).scalar_one()
        session.execute(
            text(
                "INSERT INTO media_file (user_id, filename, storage_path, file_size, content_type, "
                "status) SELECT :u, 'p' || n || '.wav', 'plan/' || n, 1, 'audio/wav', 'completed' "
                "FROM generate_series(1, :files) n"
            ),
            {"u": uid, "files": _FILES},
        )
        first_file = session.execute(
            text(
                "SELECT min(id) FROM media_file WHERE storage_path LIKE 'plan/%' AND user_id = :u"
            ),
            {"u": uid},
        ).scalar_one()
        session.execute(
            text(
                "INSERT INTO speaker (user_id, media_file_id, name) "
                "SELECT :u, f.id, 'S' || s FROM media_file f, generate_series(1, :per) s "
                "WHERE f.user_id = :u AND f.storage_path LIKE 'plan/%'"
            ),
            {"u": uid, "per": _SPEAKERS_PER_FILE},
        )
        run, _ = repo.create_run_if_absent(session, LegacyKind.V4, "speakers_v4")
        session.execute(
            text(
                "INSERT INTO voiceprint_upgrade_item (run_id, speaker_id, media_file_id, phase, "
                "file_order, status) SELECT :run, sp.id, sp.media_file_id, "
                "1 + sp.media_file_id % 3, -sp.media_file_id, "
                "CASE WHEN sp.id % 7 = 0 THEN 'skipped_privacy' "
                "WHEN sp.id % 5 = 0 THEN 'done' ELSE 'pending' END "
                "FROM speaker sp WHERE sp.user_id = :u AND sp.media_file_id >= :first"
            ),
            {"run": run.id, "u": uid, "first": first_file},
        )
        session.execute(
            text(
                "INSERT INTO speaker_identity_review (uuid, run_id, speaker_id, media_file_id, "
                "owner_user_id, organization_id, reason, created_at) "
                "SELECT gen_random_uuid(), :run, sp.id, sp.media_file_id, :u, "
                "CASE WHEN sp.id % 2 = 0 THEN :org END, 'low_confidence', "
                "now() - sp.id * interval '1 second' FROM (SELECT * FROM speaker "
                "WHERE user_id = :u ORDER BY id LIMIT 2000) sp"
            ),
            {"run": run.id, "u": uid, "org": org},
        )
        session.commit()
    return {"run": run.id, "user": uid, "org": org, "first_file": first_file}


#: Built once per schema and recipe, copied per module (``fixtures/seed_cache.py``).
PLAN_SEED = Seed(
    _seed,
    defer_foreign_keys=("speaker", *_TABLES),
    sources=(add_user, repo.create_run_if_absent),
)


def test_claim_next_file_walks_the_cursor_index(seed_session, seed_handle):
    # A cursor in the middle of the phase's pending files, read from the data, so the claim finds
    # a file after it and issues exactly two statements (no wrap-around).
    middle = seed_session.execute(
        text(
            "SELECT file_order FROM voiceprint_upgrade_item WHERE run_id = :r AND phase = 1 "
            "AND status = 'pending' ORDER BY file_order OFFSET 100 LIMIT 1"
        ),
        {"r": seed_handle["run"]},
    ).scalar_one()
    cursor = repo.Cursor(1, middle, 0)
    plans = _plans(
        seed_session, lambda: repo.claim_next_file(seed_session, seed_handle["run"], 1, cursor)
    )
    assert len(plans) == 2, "the claim wrapped around: the cursor was past the last file"
    first, second = plans[0][1], plans[1][1]
    assert_index_used(first, "ix_voiceprint_upgrade_item_cursor")
    assert_no_sort(first)  # the index yields (file_order, speaker_id) order
    assert_no_seq_scan(first, _TABLES)
    assert_index_used(second, "ix_voiceprint_upgrade_item_media_file")
    assert_no_seq_scan(second, _TABLES)


def test_the_first_claim_of_a_phase_uses_the_same_index(seed_session, seed_handle):
    plans = _plans(seed_session, lambda: repo.claim_next_file(seed_session, seed_handle["run"], 2))
    assert_index_used(plans[0][1], "ix_voiceprint_upgrade_item_cursor")
    assert_no_seq_scan(plans[0][1], _TABLES)


def test_claim_returns_a_whole_file_newest_first(seed_session, seed_handle):
    claim = repo.claim_next_file(seed_session, seed_handle["run"], 1)
    assert claim is not None and claim.items, "control: the seed has pending phase-1 items"
    newest_phase_1 = seed_session.execute(
        text(
            "SELECT max(media_file_id) FROM voiceprint_upgrade_item "
            "WHERE run_id = :r AND status = 'pending' AND phase = 1"
        ),
        {"r": seed_handle["run"]},
    ).scalar_one()
    assert claim.media_file_id == newest_phase_1
    assert claim.cursor.file_order == -newest_phase_1
    after = repo.claim_next_file(seed_session, seed_handle["run"], 1, claim.cursor)
    assert after is not None and after.media_file_id < claim.media_file_id and not after.wrapped


def test_list_reviews_owner_scope_uses_the_owner_index(seed_session, seed_handle):
    cursor = repo.ReviewCursor(datetime.now(UTC), 10**9)
    scope = repo.ReviewScope(owner_user_id=seed_handle["user"])
    plan = _plan_of(
        seed_session, lambda: repo.list_reviews(seed_session, scope, cursor, 50), "r.owner_user_id"
    )
    assert_index_used(plan, "ix_speaker_identity_review_owner_open")
    assert_no_sort(plan)
    assert_no_seq_scan(plan, _TABLES)


def test_list_reviews_org_scope_uses_the_org_index(seed_session, seed_handle):
    scope = repo.ReviewScope(organization_ids=(seed_handle["org"],))
    plan = _plan_of(seed_session, lambda: repo.list_reviews(seed_session, scope), "o.org_id")
    assert_index_used(plan, "ix_speaker_identity_review_org_open")
    assert_no_seq_scan(plan, _TABLES)


def test_list_reviews_pages_without_overlap(seed_session, seed_handle):
    scope = repo.ReviewScope(
        owner_user_id=seed_handle["user"], organization_ids=(seed_handle["org"],)
    )
    first = repo.list_reviews(seed_session, scope, None, 100)
    assert len(first) == 100
    last = first[-1]
    second = repo.list_reviews(
        seed_session, scope, repo.ReviewCursor(last.created_at, last.id), 100
    )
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
def test_the_csv_page_is_an_index_keyset_scan(seed_session, seed_handle, kind, marker):
    """Keyset on the key, no sort, no sequential scan.

    Which index serves it is the planner's choice at this size (the run holds every row, so
    ``(run_id, key)`` and the key's own index cost the same); the migration documents
    ``uq_voiceprint_upgrade_item_run_speaker`` and ``ix_speaker_identity_review_run`` for a table
    that holds several runs.
    """
    plan = _plan_of(
        seed_session,
        lambda: repo.review_csv_page(seed_session, seed_handle["run"], kind, 0, 100),
        marker,
    )
    assert_no_sort(plan)
    assert_no_seq_scan(plan, _TABLES)


def test_the_csv_pages_walk_the_whole_set_once(seed_session, seed_handle):
    seen: list[str] = []
    after = None
    for _ in range(100):
        page = repo.review_csv_page(seed_session, seed_handle["run"], CsvKind.REVIEW, after, 500)
        seen += [row.speaker_uuid for row in page.rows]
        after = page.next_after
        if after is None:
            break
    assert len(seen) == len(set(seen)) == 2000


def test_profiles_and_clusters_to_rebuild_are_keyset_probes(seed_session, seed_handle):
    plan = _plan_of(
        seed_session,
        lambda: repo.profiles_to_rebuild(seed_session, seed_handle["run"], 2, 0, 50),
        "speaker_profile p",
    )
    assert_no_seq_scan(plan, "voiceprint_upgrade_item")
    plan = _plan_of(
        seed_session,
        lambda: repo.clusters_to_rebuild(seed_session, seed_handle["run"], 0, 50),
        "speaker_cluster c",
    )
    assert_no_seq_scan(plan, "voiceprint_upgrade_item")


@pytest.mark.parametrize("which", ["machine", "human"])
def test_the_rematch_scans_probe_the_items_by_index(seed_session, seed_handle, which):
    fn = repo.machine_identity_speakers if which == "machine" else repo.human_linked_speakers
    plan = _plan_of(
        seed_session,
        lambda: fn(seed_session, seed_handle["run"], 0, 200),
        "voiceprint_upgrade_item i",
    )
    # Driven from ``speaker`` here (the seed names no identity, so the planner expects one such
    # speaker) and probing the item by index; never a scan of the items.
    assert any(
        name.startswith("ix_voiceprint_upgrade_item_")
        or name == "uq_voiceprint_upgrade_item_run_speaker"
        for name, _ in index_scans(plan)
    ), render(plan)
    assert_no_seq_scan(plan, _TABLES)


def test_done_since_uses_the_partial_index(seed_session, seed_handle):
    plan = _plan_of(
        seed_session,
        lambda: repo.done_since(seed_session, seed_handle["run"], datetime(2000, 1, 1, tzinfo=UTC)),
        "status = 'done'",
    )
    assert_index_used(plan, "ix_voiceprint_upgrade_item_done_recent")


def test_a_speaker_delete_does_not_scan_the_items(seed_session):
    """The ON DELETE CASCADE needs ix_voiceprint_upgrade_item_speaker / ..._media_file."""
    seed_session.execute(text("SET LOCAL enable_seqscan = off"))
    for table, column in (
        ("voiceprint_upgrade_item", "speaker_id"),
        ("voiceprint_upgrade_item", "media_file_id"),
        ("speaker_identity_review", "speaker_id"),
        ("speaker_identity_review", "media_file_id"),
    ):
        plan = "\n".join(
            r[0]
            for r in seed_session.execute(
                text(f"EXPLAIN SELECT 1 FROM {table} WHERE {column} = :v"), {"v": 1}
            )
        )
        assert f"Seq Scan on {table}" not in plan, plan


def _page_inserts(db, run_id: int, ids: list[int]) -> int:
    with count_statements(db.connection(), include_app_engine=False) as log:
        repo.insert_items_page(db, run_id, ids)
    return len(log.matching("INSERT INTO voiceprint_upgrade_item"))


def test_insert_items_page_is_one_statement_whatever_the_page_size(seed_session, seed_handle):
    # Every seeded speaker already has an item, so close that run and use a second one.
    seed_session.execute(
        text("UPDATE voiceprint_upgrade_run SET state = 'complete' WHERE id = :r"),
        {"r": seed_handle["run"]},
    )
    second, created = repo.create_run_if_absent(seed_session, LegacyKind.V3, "speakers_v3")
    assert created
    page = [
        r[0]
        for r in seed_session.execute(
            text("SELECT id FROM speaker WHERE user_id = :u ORDER BY id LIMIT 5000"),
            {"u": seed_handle["user"]},
        )
    ]
    assert len(page) == 5000, "control: a big page"
    assert _page_inserts(seed_session, second.id, page) == 1
    assert _page_inserts(seed_session, second.id, page[:3]) == 1
    counts = seed_session.execute(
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


def _worker_indexed(db, call) -> list[dict[str, Any]]:
    plans = [plan for _, plan in _plans(db, call)]
    for plan in plans:
        assert_no_seq_scan(plan, _WORKER_TABLES)
    return plans


def _some_speakers(db, seed_handle, n: int = 20) -> tuple[int, list[int]]:
    rows = db.execute(
        text("SELECT media_file_id, id FROM speaker WHERE media_file_id = :f ORDER BY id LIMIT :n"),
        {"f": seed_handle["first_file"], "n": n},
    ).all()
    return int(rows[0][0]), [int(r[1]) for r in rows]


def test_the_file_step_reads_are_index_lookups(seed_session, seed_handle):
    file_id, speakers = _some_speakers(seed_session, seed_handle)
    seed_session.execute(text("ANALYZE transcript_segment"))
    calls = {
        "file_snapshot": lambda: reads.file_snapshot(seed_session, file_id),
        "speaker_rows": lambda: reads.speaker_rows(seed_session, speakers),
        "speaker_segments": lambda: reads.speaker_segments(seed_session, file_id, speakers),
        "linked_profiles": lambda: reads.linked_profiles(seed_session, speakers),
    }
    plans = {name: _worker_indexed(seed_session, call) for name, call in calls.items()}
    assert all(len(p) == 1 for p in plans.values()), "each read is ONE statement"
    assert all(index_scans(p[0]) for p in plans.values()), {
        n: render(p[0]) for n, p in plans.items()
    }


def test_the_keyset_walks_are_index_scans(seed_session, seed_handle):
    (plan,) = _worker_indexed(
        seed_session, lambda: reads.done_speakers(seed_session, seed_handle["run"], 0, 500)
    )
    assert any(table == "voiceprint_upgrade_item" for _, table in index_scans(plan)), render(plan)
    (plan,) = _worker_indexed(seed_session, lambda: reads.profiles_page(seed_session, 0, 500))
    assert_index_used(plan)


def test_the_profile_uuid_lookup_uses_the_primary_key(seed_session):
    (profiles,) = _worker_indexed(
        seed_session, lambda: reads.profile_uuids(seed_session, [1, 2, 3])
    )
    assert_index_used(profiles, "speaker_profile_pkey")


def test_the_held_voice_scans_use_indexes(seed_session, seed_handle):
    from app.services.voiceprint_upgrade.repository import holds

    seed_session.execute(
        text("UPDATE media_file SET legal_hold = true WHERE id = :f"),
        {"f": seed_handle["first_file"]},
    )
    seed_session.execute(text("ANALYZE media_file"))
    assert holds.held_items_page(seed_session, seed_handle["run"], 0, 500), "control: a held item"
    calls = {
        "items": lambda: holds.held_items_page(seed_session, seed_handle["run"], 0, 500),
        "profiles": lambda: holds.held_profiles_page(seed_session, 0, 500),
        "profile_ids": lambda: holds.held_profile_ids(seed_session, [1, 2, 3]),
        "clusters": lambda: holds.held_clusters_page(seed_session, 0, 500),
    }
    plans = {name: [p for _, p in _plans(seed_session, call)] for name, call in calls.items()}
    assert all(len(p) == 1 for p in plans.values()), plans
    for (plan,) in plans.values():
        assert_no_seq_scan(
            plan,
            (
                "voiceprint_upgrade_item",
                "speaker",
                "speaker_profile",
                "speaker_cluster",
                "speaker_cluster_member",
            ),
        )


def test_the_catchup_selection_walks_the_speaker_key(seed_session):
    from app.services.voiceprint_upgrade.repository.catchup import catchup_speakers

    since = datetime(2000, 1, 1, tzinfo=UTC)
    assert catchup_speakers(seed_session, since, 0, 10), "control: the seed has untouched speakers"
    ((_, plan),) = _plans(seed_session, lambda: catchup_speakers(seed_session, since, 0, 200))
    assert ("speaker_pkey", "speaker") in index_scans(plan), render(plan)
    assert_no_seq_scan(
        plan, ("speaker", "media_file", "speaker_identity_event", "speaker_profile_blacklist")
    )


# --- the run, item and review statements the pipeline issues per step (BE-9b.5) --------------


def _natural(db, call: Callable[[], Any]) -> list[dict[str, Any]]:
    """The planner's own plan of every statement ``call`` issues (no JIT, no spill).

    For the run table: it holds a handful of rows in its life, so a forced plan would only show
    that a scan of five rows is the cheapest one.
    """
    captured = capture(db, call)
    assert captured, "the repository function issued no statement"
    return [app_explain(db, c) for c in captured]


def test_the_run_table_statements_plan_cleanly(seed_session, seed_handle):
    run = seed_handle["run"]
    opened = repo.open_run(seed_session)
    assert opened is not None
    run_row = repo.get_run(seed_session, str(opened.uuid))
    assert run_row is not None and run_row.id == run, "control: the seeded run is open"
    calls: dict[str, Callable[[], Any]] = {
        "open_run": lambda: repo.open_run(seed_session),
        "latest_run": lambda: repo.latest_run(seed_session),
        "complete_run_exists": lambda: repo.complete_run_exists(seed_session),
        "get_run": lambda: repo.get_run(seed_session, str(run_row.uuid)),
        "set_run_state": lambda: repo.set_run_state(
            seed_session, run, RunState.PAUSED, pause_reason="x", expect=[RunState.RUNNING]
        ),
        "set_run_progress": lambda: repo.set_run_progress(seed_session, run, Phase.EMBED_1, {}),
        "set_throttle": lambda: repo.set_throttle(seed_session, run, 50),
        "set_engine_fingerprint": lambda: repo.set_engine_fingerprint(seed_session, run, {}),
        "replace_totals": lambda: repo.replace_totals(seed_session, run, run_row.totals),
        "bump_totals": lambda: repo.bump_totals(seed_session, run, {"done": 1}),
    }
    for name, call in calls.items():
        assert _natural(seed_session, call), name


def test_the_run_writes_find_the_run_by_its_key(seed_session, seed_handle):
    plan = _plan_of(
        seed_session,
        lambda: repo.set_throttle(seed_session, seed_handle["run"], 50),
        "UPDATE voiceprint_upgrade_run",
    )
    assert_index_used(plan, "voiceprint_upgrade_run_pkey")


def test_the_item_statements_use_the_run_and_speaker_indexes(seed_session, seed_handle):
    run = seed_handle["run"]
    speakers = [
        int(r[0])
        for r in seed_session.execute(
            text("SELECT speaker_id FROM voiceprint_upgrade_item WHERE run_id = :r LIMIT 20"),
            {"r": run},
        )
    ]
    calls = {
        "scopes_of_speakers": lambda: repo.scopes_of_speakers(seed_session, speakers),
        "item_status_counts": lambda: repo.item_status_counts(seed_session, run),
        "harmonize_file_phases": lambda: repo.harmonize_file_phases(seed_session, run),
        "mark_items": lambda: repo.mark_items(
            seed_session, run, [repo.ItemUpdate(speakers[0], ItemStatus.DONE)]
        ),
    }
    for name, call in calls.items():
        for _, plan in _plans(seed_session, call):
            assert_no_seq_scan(plan, _TABLES), name


def test_the_review_reads_use_the_review_indexes(seed_session, seed_handle):
    review = seed_session.execute(
        text("SELECT uuid, id FROM speaker_identity_review ORDER BY id LIMIT 1")
    ).one()
    ids = [int(review.id)]
    scope = repo.ReviewScope(
        owner_user_id=seed_handle["user"], organization_ids=(seed_handle["org"],)
    )
    calls = {
        "review_display_rows": lambda: review_display.review_display_rows(seed_session, ids),
        "review_position": lambda: review_display.review_position(seed_session, str(review.uuid)),
        "get_review": lambda: repo.get_review(seed_session, str(review.uuid)),
        "count_open_reviews": lambda: repo.count_open_reviews(seed_session, scope),
        "speaker_for_review": lambda: review_display.speaker_for_review(seed_session, 1),
        "profile_organization": lambda: review_display.profile_organization(seed_session, 1),
    }
    for name, call in calls.items():
        for _, plan in _plans(seed_session, call):
            assert_no_seq_scan(plan, _TABLES), name


def test_the_review_writes_use_the_review_indexes(seed_session, seed_handle):
    speaker = int(
        seed_session.execute(
            text("SELECT speaker_id FROM speaker_identity_review ORDER BY id LIMIT 1")
        ).scalar_one()
    )
    review_id = int(
        seed_session.execute(
            text("SELECT id FROM speaker_identity_review ORDER BY id LIMIT 1")
        ).scalar_one()
    )
    user = seed_handle["user"]
    new = repo.NewReview(
        speaker_id=speaker,
        media_file_id=seed_handle["first_file"],
        owner_user_id=user,
        reason=ReviewReason.OUTLIER,
    )
    calls = {
        "insert_reviews": lambda: repo.insert_reviews(seed_session, [new]),
        "resolve_review": lambda: repo.resolve_review(
            seed_session, review_id, resolution=ReviewResolution.KEPT, user_id=user
        ),
        "void_open_reviews_of_speakers": lambda: repo.void_open_reviews_of_speakers(
            seed_session, [speaker]
        ),
        "void_open_reviews_of_owner": lambda: repo.void_open_reviews_of_owner(
            seed_session, user_id=user
        ),
        "reown_reviews": lambda: repo.reown_reviews(
            seed_session, [seed_handle["first_file"]], from_user_id=user, to_user_id=user
        ),
    }
    for name, call in calls.items():
        for _, plan in _plans(seed_session, call):
            assert_no_seq_scan(plan, "speaker_identity_review"), name


def test_a_page_of_reviews_across_organizations_is_one_statement(seed_session, seed_handle):
    """Red against the per-organization loop: one SELECT per organization id."""
    orgs = tuple(range(seed_handle["org"], seed_handle["org"] + 5))
    scope = repo.ReviewScope(organization_ids=orgs)
    with count_statements(seed_session.connection(), include_app_engine=False) as log:
        repo.list_reviews(seed_session, scope, None, 50)
        repo.count_open_reviews(seed_session, scope)
    assert len(log.matching("speaker_identity_review")) == 2


def test_rows_changed_counts_the_rows_an_update_touched(seed_session, seed_handle):
    result = seed_session.execute(
        text("UPDATE voiceprint_upgrade_run SET throttle_pct = 40 WHERE id = :r"),
        {"r": seed_handle["run"]},
    )
    assert rows_changed(result) == 1
