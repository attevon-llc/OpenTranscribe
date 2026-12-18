"""The file-status dashboard, task and segment lookups plan over a library-sized world.

Every statement of ``user_file_queries`` (the caller's own status dashboard and retry checks),
``task_endpoint_queries`` and ``task_list_query`` (``GET /tasks``), ``transcript_segment_queries``
and ``file_owner_queries`` is captured and explained in natural mode as the request role
(``app_plan``) over ``plan_worlds.LIBRARY_SEED``, which carries a transcription task per file and
a summarization task for every second completed one. Needs Postgres.

Per statement, where it applies: (a) the named index is read, (b) no sequential scan of a big
table, (c) the owner column is in the index condition, (d) no spill and no JIT (``app_plan``),
(e) a page or point read stays far under the table, (f) statements do not grow with rows.

Two reads are aggregates over a whole set and are judged as such (one pass, no per-row subplan):
the caller's status counts, and the instance-wide health counts, which are answered from the
narrow status indexes rather than the tables. The ``GET /tasks`` page sorts on a lateral column
(the current task's creation time) no index can hold; for a light owner it is bounded, for the
heavy owner it is one pass over their files with one task-index probe each (see the leftover in
``task_list_query``'s docstring).
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import plan_worlds as pw
import pytest
from app_plan import app_explain
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_scope_in_index_cond
from app_plan import capture
from app_plan import explain_last
from app_plan import nodes
from app_plan import render
from app_plan import rows_read
from app_plan import scanned
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from plan_worlds import indexes_led_by
from sqlalchemy import select
from sqlalchemy import text

from app.models.media import MediaFile
from app.models.task import Task
from app.models.user import User
from app.services.access.platform_bypass import PlatformBypass
from app.services.files import file_owner_queries
from app.services.files import user_file_queries as ufq
from app.services.jobs import task_endpoint_queries as teq
from app.services.jobs.task_list_query import TaskListFilters
from app.services.jobs.task_list_query import list_task_page
from app.services.jobs.task_list_query import visible_files_query
from app.services.transcription import cancelled_run_queries as crq
from app.services.transcripts import transcript_segment_queries as tsq
from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user", "task")
PAGE = 25
POINT = 10
#: A clock inside the world's upload window (uploads run from BASE_TIME for ~14 days).
WORLD_NOW = datetime(2026, 1, 14, tzinfo=UTC)
NO_TASK_FILTERS = TaskListFilters()


def _plan(db, call) -> dict[str, Any]:
    plan: dict[str, Any] = explain_last(db, call, analyze=True)
    assert_no_seq_scan(plan, BIG_TABLES)
    return plan


def _reads_one_of(plan: dict[str, Any], names: set[str]) -> None:
    assert index_names_read(plan) & names, f"none of {sorted(names)} read\n{render(plan)}"


def _point(db, call, led_by: set[str]) -> None:
    plan = _plan(db, call)
    _reads_one_of(plan, led_by)
    assert scanned(plan) < POINT, render(plan)


def _indexes_holding(db, table: str, column: str) -> set[str]:
    """The valid indexes of ``table`` with ``column`` among their key columns: an index-only
    count by status reads ``status`` from any of them, not only the one it leads."""
    rows = db.execute(
        text(
            "SELECT i.relname FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid "
            "JOIN pg_class t ON t.oid = x.indrelid JOIN pg_attribute a ON a.attrelid = t.oid "
            "AND a.attnum = ANY(x.indkey::int2[]) WHERE t.relname = :t AND a.attname = :c "
            "AND x.indisvalid"
        ),
        {"t": table, "c": column},
    )
    names = {str(r[0]) for r in rows}
    assert names, f"no index of {table} holds {column}"
    return names


def _one(db, sql: str, **params) -> Any:
    return db.execute(text(sql), params).scalar_one()


def _per_row_subplans(plan: dict[str, Any]) -> list[str]:
    return [
        str(n.get("Subplan Name"))
        for n in nodes(plan)
        if n.get("Parent Relationship") == "SubPlan" and int(n.get("Actual Loops", 1)) > 1
    ]


def _a_file_of(db, owner: int) -> int:
    return int(_one(db, "SELECT min(id) FROM media_file WHERE user_id = :u", u=owner))


def _summarized_file(db, owner: int, org: int) -> int:
    """A file of ``owner`` in ``org`` with both a transcription and a summarization task."""
    return int(
        _one(
            db,
            "SELECT min(t.media_file_id) FROM task t JOIN media_file m ON m.id = t.media_file_id "
            "WHERE t.task_type = 'summarization' AND m.user_id = :u AND m.organization_id = :o",
            u=owner,
            o=org,
        )
    )


# --- the caller's status dashboard -----------------------------------------------------------


@pytest.mark.parametrize("owner", ["small_member_a", "big_a"])
def test_the_status_counts_read_the_owners_files_once(seed_session, seed_handle, owner):
    db, h = seed_session, seed_handle
    me = h[owner]

    def counts() -> list[Any]:
        return ufq.status_count_rows(
            db, user_id=me, organization_id=h["org_a"], include_quarantined=False
        )

    by_status = {str(getattr(s, "value", s)): n for s, n in counts()}
    # Every 50th upload fails and every tenth is personal, so organization A holds no failures.
    assert set(by_status) == {"completed", "processing"}
    plan = explain_last(db, counts, analyze=True)
    assert not _per_row_subplans(plan), render(plan)
    owned = int(_one(db, "SELECT count(*) FROM media_file WHERE user_id = :u", u=me))
    if owner == "small_member_a":
        assert_no_seq_scan(plan, BIG_TABLES)
        assert_scope_in_index_cond(plan, "media_file", "user_id")
        assert rows_read(plan, "media_file") <= owned, render(plan)
    else:
        # 40% of the library: one pass, whichever access path the planner prices lower.
        total = int(_one(db, "SELECT count(*) FROM media_file"))
        assert rows_read(plan, "media_file") <= total, render(plan)


def test_the_problem_list_reads_the_owners_problems_not_their_library(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["big_a"]

    def problems() -> list[MediaFile]:
        # Personal scope: the heavy owner's failures are all personal files (every 50th upload).
        return ufq.problem_files(
            db, user_id=me, organization_id=None, include_quarantined=False, now=WORLD_NOW
        )

    rows = problems()
    assert rows and len(rows) <= ufq.PROBLEM_LIMIT
    assert {str(getattr(r.status, "value", r.status)) for r in rows} <= {"error", "processing"}
    plan = _plan(db, problems)
    assert_scope_in_index_cond(plan, "media_file", "user_id")
    owned = int(_one(db, "SELECT count(*) FROM media_file WHERE user_id = :u", u=me))
    assert rows_read(plan, "media_file") < owned // 4, render(plan)


def test_the_recent_list_is_a_bounded_walk_of_the_upload_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["big_a"]

    def recent() -> list[MediaFile]:
        return ufq.recent_files(
            db, user_id=me, organization_id=h["org_a"], include_quarantined=False, now=WORLD_NOW
        )

    assert len(recent()) == ufq.RECENT_LIMIT
    plan = _plan(db, recent)
    # Only the heavy owners upload inside the window, and this one holds 40% of the library:
    # the planner walks either its owner index or the upload-time index from the window's
    # start. Both are an ordered index walk that an index condition bounds.
    walked = indexes_led_by(db, "media_file", "user_id") | indexes_led_by(
        db, "media_file", "upload_time"
    )
    _reads_one_of(plan, walked)
    scans = [n for n in nodes(plan) if n.get("Relation Name") == "media_file"]
    assert scans and all(n.get("Index Cond") for n in scans), render(plan)
    assert scanned(plan) < 10 * ufq.RECENT_LIMIT, render(plan)


def test_a_files_tasks_are_read_through_the_task_file_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    file_id = _summarized_file(db, h["big_a"], h["org_a"])
    by_file = indexes_led_by(db, "task", "media_file_id")

    assert len(ufq.tasks_of_file(db, file_id)) == 2
    since = datetime(2025, 12, 1, tzinfo=UTC)
    latest = ufq.latest_task_created_since(db, file_id, since)
    assert latest is not None and latest.task_type == "summarization"
    assert [t.status for t in ufq.tasks_in_status(db, file_id, ["completed"])] == [
        "completed",
        "completed",
    ]
    for call in (
        lambda: ufq.tasks_of_file(db, file_id),
        lambda: ufq.latest_task_created_since(db, file_id, since),
        lambda: ufq.tasks_in_status(db, file_id, ["completed"]),
    ):
        _point(db, call, by_file)


# --- the task endpoints ----------------------------------------------------------------------


def test_one_files_task_rows_are_point_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = db.get(User, h["big_a"])
    assert me is not None
    file_id = _summarized_file(db, me.id, h["org_a"])
    none = PlatformBypass.none()

    rows = teq.task_rows_with_active_id(db, me, h["org_a"], none, file_id)
    assert {r.media_file_id for r in rows} == {file_id} and len(rows) == 2
    plan = _plan(db, lambda: teq.task_rows_with_active_id(db, me, h["org_a"], none, file_id))
    _reads_one_of(plan, indexes_led_by(db, "task", "media_file_id"))
    assert scanned(plan) < POINT, render(plan)

    found = teq.find_visible_media_file(db, file_id, me, h["org_a"], none)
    assert found is not None and found.id == file_id
    _point(
        db,
        lambda: teq.find_visible_media_file(db, file_id, me, h["org_a"], none),
        indexes_led_by(db, "media_file", "id"),
    )


def test_task_rows_by_their_celery_id_are_primary_key_probes(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = db.get(User, h["big_a"])
    assert me is not None
    task_id = f"plan-lib-transcription-{_a_file_of(db, me.id)}"
    by_id = indexes_led_by(db, "task", "id")

    assert teq.get_task(db, task_id) is not None
    row = teq.find_task_row(db, task_id, me, PlatformBypass.none())
    assert row is not None and row.user_id == me.id
    assert teq.find_task_row(db, task_id, db.get(User, h["big_b"]), PlatformBypass.none()) is None
    _point(db, lambda: teq.get_task(db, task_id), by_id)
    _point(db, lambda: teq.find_task_row(db, task_id, me, PlatformBypass.none()), by_id)


def test_the_active_progress_names_files_by_uuid_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = db.get(User, h["big_a"])
    assert me is not None
    mine = [
        str(u)
        for u in db.execute(
            select(MediaFile.uuid).where(MediaFile.user_id == me.id).order_by(MediaFile.id).limit(5)
        ).scalars()
    ]
    theirs = str(
        db.execute(select(MediaFile.uuid).where(MediaFile.user_id == h["big_b"]).limit(1)).scalar()
    )

    def visible() -> set[str]:
        return teq.visible_file_uuids(db, [*mine, theirs], me, h["org_a"], PlatformBypass.none())

    # The heavy owner's first five uploads are all organization A's (every tenth is personal).
    assert visible() == set(mine)
    assert theirs not in visible()
    plan = _plan(db, visible)
    _reads_one_of(plan, indexes_led_by(db, "media_file", "uuid"))
    assert scanned(plan) < POINT, render(plan)


def test_the_open_tasks_of_a_file_use_the_file_status_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    processing = int(
        _one(
            db,
            "SELECT min(id) FROM media_file WHERE user_id = :u AND status = 'processing'",
            u=h["big_a"],
        )
    )

    assert [t.status for t in teq.open_tasks_of_file(db, processing)] == ["in_progress"]
    _point(
        db,
        lambda: teq.open_tasks_of_file(db, processing),
        indexes_led_by(db, "task", "media_file_id"),
    )


@pytest.mark.parametrize(
    ("call", "table"),
    [(teq.task_status_counts, "task"), (teq.file_status_counts, "media_file")],
    ids=["tasks", "files"],
)
def test_the_health_counts_are_answered_from_the_status_index(seed_session, call, table):
    """Instance-wide counts by status: an index-only scan of the narrow status index, not a
    read of every row of the table."""
    db = seed_session

    row = call(db)
    assert row.total == int(_one(db, f"SELECT count(*) FROM {table}")) > 0
    plan = explain_last(db, lambda: call(db), analyze=True)
    assert_no_seq_scan(plan, table)
    only = [n for n in nodes(plan) if n["Node Type"] == "Index Only Scan"]
    assert only, render(plan)
    assert {n["Index Name"] for n in only} & _indexes_holding(db, table, "status"), render(plan)


# --- GET /tasks ------------------------------------------------------------------------------


def _task_page(db, owner: int, org: int, cursor: str | None = None, size: int = PAGE):
    from app.utils.db_helpers import owned_in_tenant

    base = visible_files_query(
        db,
        owned_in_tenant(MediaFile, user_id=owner, organization_id=org),
        include_quarantined=False,
    )
    return list_task_page(db, base, filters=NO_TASK_FILTERS, cursor=cursor, page_size=size)


def test_a_light_owners_task_page_is_bounded(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    rows, cursor = _task_page(db, me, h["org_a"])
    assert len(rows) == PAGE and cursor is not None
    for page_cursor in (None, cursor):
        plan = _plan(db, lambda c=page_cursor: _task_page(db, me, h["org_a"], c))
        assert_scope_in_index_cond(plan, "media_file", "user_id")
        assert_scope_in_index_cond(plan, "task", "media_file_id")
        assert rows_read(plan, "media_file") <= pw.SMALL_FILES, render(plan)


def test_a_heavy_owners_task_page_is_one_pass_with_one_task_probe_per_file(
    seed_session, seed_handle
):
    db, h = seed_session, seed_handle
    me = h["big_a"]
    owned = int(
        _one(
            db,
            "SELECT count(*) FROM media_file WHERE user_id = :u AND organization_id = :o",
            u=me,
            o=h["org_a"],
        )
    )

    rows, _cursor = _task_page(db, me, h["org_a"])
    assert len(rows) == PAGE
    plan = explain_last(db, lambda: _task_page(db, me, h["org_a"]), analyze=True)
    assert_no_seq_scan(plan, "task")
    assert_scope_in_index_cond(plan, "task", "media_file_id")
    total = int(_one(db, "SELECT count(*) FROM media_file"))
    assert rows_read(plan, "media_file") <= total, render(plan)
    probes = [n for n in nodes(plan) if n.get("Relation Name") == "task"]
    assert probes and all(int(n.get("Actual Loops", 1)) <= owned for n in probes), render(plan)


def test_a_task_page_costs_the_same_statements_for_any_size(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]
    got: list[Any] = []

    def call(size: int) -> None:
        rows, _cursor = _task_page(db, me, h["org_a"], size=size)
        got[:] = rows

    def control(size: int) -> None:
        assert len(got) == size, f"control: {len(got)} rows, {size} asked"

    count_at_two_sizes(call, db.connection(), budget=1, control=control)


# --- segments and owners ---------------------------------------------------------------------


def test_a_speakers_segment_count_reads_its_segments_by_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    speaker_id, file_id = db.execute(
        text(
            "SELECT s.id, s.media_file_id FROM speaker s JOIN transcript_segment t "
            "ON t.speaker_id = s.id WHERE s.user_id = :u ORDER BY s.id LIMIT 1"
        ),
        {"u": h["big_a"]},
    ).one()

    assert (
        tsq.count_speaker_segments(db, speaker_id) == pw.SEGMENTS_PER_FILE // pw.SPEAKERS_PER_FILE
    )
    plan = _plan(db, lambda: tsq.count_speaker_segments(db, speaker_id))
    assert_scope_in_index_cond(plan, "transcript_segment", "speaker_id")
    assert scanned(plan) < 2 * pw.SEGMENTS_PER_FILE, render(plan)
    speaker = tsq.get_speaker(db, speaker_id)
    assert speaker is not None and speaker.media_file_id == file_id
    media = tsq.get_segment_media_file(db, file_id)
    assert media is not None and media.id == file_id
    _point(db, lambda: tsq.get_speaker(db, speaker_id), indexes_led_by(db, "speaker", "id"))
    _point(
        db, lambda: tsq.get_segment_media_file(db, file_id), indexes_led_by(db, "media_file", "id")
    )


def test_distinct_owner_ids_of_an_owned_scope_read_the_owner_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    scope = MediaFile.user_id.in_([h["small_member_a"], h["small_member_b"]])
    stmt = file_owner_queries.distinct_owner_ids(scope)

    assert set(db.execute(stmt).scalars()) == {h["small_member_a"], h["small_member_b"]}
    plans = [app_explain(db, c, analyze=True) for c in capture(db, lambda: db.execute(stmt).all())]
    assert len(plans) == 1
    assert_no_seq_scan(plans[0], BIG_TABLES)
    assert_index_used(plans[0])
    assert rows_read(plans[0], "media_file") <= 2 * pw.SMALL_FILES, render(plans[0])


def test_the_task_and_status_reads_issue_one_statement_each(seed_session, seed_handle):
    """Guard against a lazy load sneaking into a dashboard read: each is one statement."""
    db, h = seed_session, seed_handle
    me = h["small_member_a"]
    for call in (
        lambda: ufq.status_count_rows(
            db, user_id=me, organization_id=h["org_a"], include_quarantined=False
        ),
        lambda: ufq.recent_files(
            db, user_id=me, organization_id=h["org_a"], include_quarantined=False, now=WORLD_NOW
        ),
        lambda: teq.file_status_counts(db),
    ):
        assert len(capture(db, call)) == 1


def test_a_problem_list_is_capped(seed_session, seed_handle):
    """A heavy owner with hundreds of failed files gets the newest ``PROBLEM_LIMIT``; the status
    counts beside it carry the totals."""
    db, h = seed_session, seed_handle
    errors = int(
        _one(
            db,
            "SELECT count(*) FROM media_file WHERE user_id = :u AND organization_id IS NULL "
            "AND status = 'error'",
            u=h["big_a"],
        )
    )
    rows = ufq.problem_files(
        db,
        user_id=h["big_a"],
        organization_id=None,
        include_quarantined=False,
        now=WORLD_NOW + timedelta(days=1),
    )

    assert errors > ufq.PROBLEM_LIMIT  # control: more problems than the cap
    assert len(rows) == ufq.PROBLEM_LIMIT
    times = [r.upload_time for r in rows]
    assert None not in times
    assert times == sorted((t for t in times if t is not None), reverse=True)


def test_a_files_transcript_presence_is_an_index_probe_on_its_segments(seed_session, seed_handle):
    db = seed_session
    with_segments = int(
        _one(db, "SELECT media_file_id FROM transcript_segment ORDER BY id LIMIT 1")
    )
    without = int(
        _one(
            db,
            "SELECT id FROM media_file m WHERE NOT EXISTS "
            "(SELECT 1 FROM transcript_segment t WHERE t.media_file_id = m.id) ORDER BY id LIMIT 1",
        )
    )
    led_by = indexes_led_by(db, "transcript_segment", "media_file_id")

    assert tsq.file_has_transcript(db, with_segments) is True
    assert tsq.file_has_transcript(db, without) is False
    assert tsq.files_with_transcript(db, [with_segments, without]) == {with_segments}
    _point(db, lambda: tsq.file_has_transcript(db, with_segments), led_by)
    plan = _plan(db, lambda: tsq.files_with_transcript(db, [with_segments, without]))
    _reads_one_of(plan, led_by)


def test_cancelling_a_run_reads_its_task_row_by_primary_key(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = db.get(User, h["big_a"])
    assert me is not None
    task_id = f"plan-lib-transcription-{_a_file_of(db, me.id)}"

    _point(db, lambda: crq.mark_task_cancelled(db, task_id), indexes_led_by(db, "task", "id"))
    row = db.get(Task, task_id)
    assert row is not None
    assert (row.status, row.error_message) == ("failed", crq.CANCELLED_BY_USER)
