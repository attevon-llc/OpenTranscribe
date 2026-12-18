"""Tests for ``app.services.system.stats_helpers`` — the consolidated admin/system stats
aggregate queries (issue #474).

Every function here runs a FILTER-based aggregate over a WHOLE table
(``user``/``media_file``/``task``), and these tests run against the shared dev
Postgres. That makes the counts they return a piece of **globally mutable state**:
the suite runs under ``-n auto --dist loadgroup``, and several tests elsewhere
deliberately commit rows on a *second* connection — insert-race tests that need a
real committed FK target, ``test_redaction_task_tracking.py``'s ``SessionLocal()`` setup, and
the ~20 app paths that open their own ``SessionLocal()`` inside a ``TestClient``
request. ``db_session``'s savepoint hides *our* writes from *them*, but it cannot
hide *their* commits from *us*: the session reads at READ COMMITTED, so a row
another worker commits mid-test becomes visible to the very next statement.

This file used to take a ``before``/``after`` pair around seeding N rows and
assert the delta was exactly N. That is unsound for exactly the reason above, and
it failed in the gate: ``assert (18 - 14) == 2`` — two users a concurrent worker
created and later deleted landed inside the measurement window.

So the tables are **shadowed** instead (``isolated_user_table`` /
``isolated_file_tables`` / ``isolated_task_table``). ``CREATE TEMP TABLE "user"
(LIKE public."user" INCLUDING ALL)`` puts an empty copy in this connection's
private ``pg_temp_*`` schema, which PostgreSQL searches *before* ``public`` when
resolving an unqualified relation name — and every query in ``stats_helpers``
(and every ORM write here) names its table unqualified. The code under test is
therefore pointed at a table no other connection can see or write to, which buys
two things a delta never could:

* **Exact assertions.** ``get_user_stats(db) == {"total": 2, "new": 2}`` instead
  of a delta, so the numbers are pinned rather than merely differenced. That is
  also what lets ``test_a_user_created_eight_days_ago_counts_in_total_but_not_new``
  exist at all — the seven-day FILTER predicate had no negative case before,
  because with live data mixed in there was no way to state one.
* **Immunity to concurrent writers**, by construction rather than by hoping the
  window stays quiet.

``LIKE`` never copies foreign keys, so the shadows are also free of FK edges back
into ``public`` — a shadowed ``media_file`` row can carry a real ``user_id`` and a
shadowed ``speaker`` can point at a shadowed ``media_file``. The temp tables are
created inside ``db_session``'s outer transaction and vanish when it rolls back at
teardown; ``TestTableShadowing`` is the guard that the shadowing is really in
effect, since a shadow that silently failed to apply would turn every exact
assertion below into an assertion about live dev data.

``eta_from_counts``'s division-based ``files_per_hour``/``hours_remaining`` is
additionally covered with a tiny hand-built fake session (not ``unittest.mock`` —
a two-method stand-in for the exact ``db.query(func.count()).filter(...).scalar()``
chain the function calls), because those branches are pure arithmetic and deserve
coverage that does not need a database at all.
"""

from __future__ import annotations

import time
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import bindparam
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.queues import CeleryQueues
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.task import Task
from app.models.transcript_segment import TranscriptSegment
from app.models.user import User
from app.services.system.stats_helpers import eta_from_counts
from app.services.system.stats_helpers import format_bytes
from app.services.system.stats_helpers import get_file_stats
from app.services.system.stats_helpers import get_models_info
from app.services.system.stats_helpers import get_queue_depths
from app.services.system.stats_helpers import get_recent_tasks
from app.services.system.stats_helpers import get_task_and_timing_stats
from app.services.system.stats_helpers import get_task_stats
from app.services.system.stats_helpers import get_throughput_and_eta
from app.services.system.stats_helpers import get_user_stats
from app.services.system.stats_helpers import table_row_counts
from app.utils.task_utils import TASK_STATUS_COMPLETED
from app.utils.task_utils import TASK_STATUS_FAILED
from app.utils.task_utils import TASK_STATUS_IN_PROGRESS
from app.utils.task_utils import TASK_STATUS_PENDING


def _make_user(db_session, *, is_active: bool = True, role: str = "user") -> User:
    from app.core.security import get_password_hash

    uid = uuid_pkg.uuid4().hex[:10]
    user = User(
        email=f"stats-fixture-{uid}@example.com",
        full_name="Stats Fixture",
        hashed_password=get_password_hash("password123"),  # throwaway fixture row
        is_active=is_active,
        is_superuser=role == "super_admin",
        role=role,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _make_media_file(
    db_session,
    user_id: int,
    *,
    status: str = "completed",
    file_size: int = 100,
    duration: float | None = None,
    completed_at: datetime | None = None,
) -> MediaFile:
    fuuid = uuid_pkg.uuid4()
    media_file = MediaFile(
        uuid=fuuid,
        filename=f"stats-fixture-{fuuid.hex[:8]}.wav",
        storage_path=f"media/stats-fixture/{fuuid}.wav",
        content_type="audio/wav",
        file_size=file_size,
        duration=duration,
        user_id=user_id,
        status=status,
        completed_at=completed_at,
    )
    db_session.add(media_file)
    db_session.commit()
    db_session.refresh(media_file)
    return media_file


def _make_task(
    db_session,
    user_id: int,
    *,
    status: str,
    task_type: str = "transcription",
    created_at: datetime | None = None,
    completed_at: datetime | None = None,
) -> Task:
    task = Task(
        id=f"stats-fixture-task-{uuid_pkg.uuid4().hex[:12]}",
        user_id=user_id,
        task_type=task_type,
        status=status,
        created_at=created_at if created_at is not None else datetime.now(UTC),
        completed_at=completed_at,
    )
    db_session.add(task)
    db_session.commit()
    db_session.refresh(task)
    return task


# ---------------------------------------------------------------------------
# Table shadowing — see the module docstring for WHY. The SQL is written out at
# each call site rather than built from a table name, both so it stays static
# (no interpolation into a DDL string) and so ``test_ddl_marker_discipline.py``
# can see the literal ``CREATE TEMP TABLE`` it exempts from ``ddl_exclusive``:
# a temp table lives in a session-private ``pg_temp_*`` schema and takes no lock
# any other worker can wait on.
# ---------------------------------------------------------------------------


@pytest.fixture
def isolated_user_table(db_session):
    """Point every unqualified ``"user"`` reference at an empty private copy."""
    db_session.execute(text('CREATE TEMP TABLE "user" (LIKE public."user" INCLUDING ALL)'))


@pytest.fixture
def isolated_file_tables(db_session):
    """Shadow the three tables ``get_file_stats`` reads.

    ``media_file`` alone is not enough: ``get_file_stats`` also counts
    ``transcript_segment`` and ``speaker`` with their own whole-table aggregates,
    so leaving either unshadowed would leave that half of the assertion measuring
    live dev data.
    """
    db_session.execute(text("CREATE TEMP TABLE media_file (LIKE public.media_file INCLUDING ALL)"))
    db_session.execute(
        text("CREATE TEMP TABLE transcript_segment (LIKE public.transcript_segment INCLUDING ALL)")
    )
    db_session.execute(text("CREATE TEMP TABLE speaker (LIKE public.speaker INCLUDING ALL)"))


@pytest.fixture
def isolated_task_table(db_session):
    """Shadow ``task``.

    This replaces a ``db_session.query(Task).delete()``, which was exact only
    until another worker committed a ``Task`` between the delete and the
    assertion (``test_redaction_task_tracking.py`` opens a real ``SessionLocal()``
    and does exactly that). The delete also took row locks on every task in the
    shared dev database purely to roll them back again.
    """
    db_session.execute(text("CREATE TEMP TABLE task (LIKE public.task INCLUDING ALL)"))


def _public_rows_matching(db_session, statement: str, values: list[str]) -> int:
    """Count rows in the ``public`` table that match ``values``.

    Deliberately scoped to identifiers this test generated, so the guard is not
    itself a whole-table count that a concurrent writer could move.
    """
    stmt = text(statement).bindparams(bindparam("values", expanding=True))
    return int(db_session.execute(stmt, {"values": values}).scalar_one())


class TestTableShadowing:
    """Guard the guard: prove the shadows really are in effect.

    Without them every exact assertion in this file silently becomes an assertion
    about whatever the shared dev database happens to hold, which is the failure
    mode this file was rewritten to remove. Each test seeds through the ORM (an
    unqualified write) and then looks for those exact rows in the ``public``
    table — scoped by identifier, so no concurrent writer can influence the
    result. With the fixture removed, the seeded rows land in ``public`` and both
    assertions fail.
    """

    def test_user_writes_land_in_the_shadow_not_in_public(self, db_session, isolated_user_table):
        users = [_make_user(db_session), _make_user(db_session)]

        assert get_user_stats(db_session)["total"] == 2
        assert (
            _public_rows_matching(
                db_session,
                'SELECT count(*) FROM public."user" WHERE email IN :values',
                [u.email for u in users],
            )
            == 0
        )

    def test_media_writes_land_in_the_shadow_not_in_public(
        self, db_session, normal_user, isolated_file_tables
    ):
        files = [
            _make_media_file(db_session, normal_user.id),
            _make_media_file(db_session, normal_user.id),
        ]

        assert get_file_stats(db_session)["total"] == 2
        # Scoped by storage_path, not filename: both are unique per seeded row, but
        # ``MediaFile.filename`` is ``Mapped[str | None]`` while ``storage_path`` is
        # ``Mapped[str]``, so this one needs no None-handling to be type-correct.
        assert (
            _public_rows_matching(
                db_session,
                "SELECT count(*) FROM public.media_file WHERE storage_path IN :values",
                [f.storage_path for f in files],
            )
            == 0
        )

    def test_task_writes_land_in_the_shadow_not_in_public(
        self, db_session, normal_user, isolated_task_table
    ):
        tasks = [
            _make_task(db_session, normal_user.id, status=TASK_STATUS_PENDING),
            _make_task(db_session, normal_user.id, status=TASK_STATUS_COMPLETED),
        ]

        assert get_task_stats(db_session)["total"] == 2
        assert (
            _public_rows_matching(
                db_session,
                "SELECT count(*) FROM public.task WHERE id IN :values",
                [t.id for t in tasks],
            )
            == 0
        )


# ---------------------------------------------------------------------------
# get_user_stats
# ---------------------------------------------------------------------------


class TestGetUserStats:
    def test_default_counts_users_created_just_now_as_new(self, db_session, isolated_user_table):
        assert get_user_stats(db_session) == {"total": 0, "new": 0}

        _make_user(db_session)
        _make_user(db_session)

        # Exact-dict equality also pins the key set: no breakdown key may leak in.
        assert get_user_stats(db_session) == {"total": 2, "new": 2}

    def test_a_user_created_eight_days_ago_counts_in_total_but_not_new(
        self, db_session, isolated_user_table
    ):
        """The negative case for the seven-day FILTER predicate.

        ``new`` is the only thing separating this from a plain ``COUNT(*)``, and
        nothing exercised the "outside the window" side of it before.
        """
        _make_user(db_session)
        stale = _make_user(db_session)
        stale.created_at = datetime.now(UTC) - timedelta(days=8)
        db_session.commit()

        assert get_user_stats(db_session) == {"total": 2, "new": 1}

    def test_breakdown_reports_active_inactive_and_superuser_counts(
        self, db_session, isolated_user_table
    ):
        assert get_user_stats(db_session, include_breakdown=True) == {
            "total": 0,
            "active": 0,
            "inactive": 0,
            "superusers": 0,
            "new": 0,
        }

        _make_user(db_session, is_active=True)
        _make_user(db_session, is_active=True, role="super_admin")
        _make_user(db_session, is_active=False)

        after = get_user_stats(db_session, include_breakdown=True)

        assert after == {
            "total": 3,
            "active": 2,
            "inactive": 1,
            "superusers": 1,
            "new": 3,
        }
        # inactive is DERIVED as total - active; assert the identity explicitly so a
        # future implementation that starts counting it directly still has to agree.
        assert after["inactive"] == after["total"] - after["active"]


# ---------------------------------------------------------------------------
# get_file_stats
# ---------------------------------------------------------------------------


class TestGetFileStats:
    def test_default_totals_and_sums(self, db_session, normal_user, isolated_file_tables):
        assert get_file_stats(db_session) == {
            "total": 0,
            "new": 0,
            "total_duration": 0,
            "total_size": 0,
            "trashed_files": 0,
            "trashed_bytes": 0,
            "segments": 0,
            "speakers": 0,
            "segments_estimated": False,
            "speakers_estimated": False,
        }

        _make_media_file(db_session, normal_user.id, file_size=1000, duration=10.5)
        _make_media_file(db_session, normal_user.id, file_size=2000, duration=5.25)

        assert get_file_stats(db_session) == {
            "total": 2,
            "new": 2,
            "total_duration": 15.75,
            "total_size": 3000,
            "trashed_files": 0,
            "trashed_bytes": 0,
            "segments": 0,
            "speakers": 0,
            "segments_estimated": False,
            "speakers_estimated": False,
        }

    def test_trashed_files_stay_in_the_totals_and_are_counted_apart(
        self, db_session, normal_user, isolated_file_tables
    ):
        """A trashed file still holds storage until its purge; a quarantined one is not trash."""
        from app.services.trash.trash_service import TRASH_ORIGIN_USER

        _make_media_file(db_session, normal_user.id, file_size=1000)
        trashed = _make_media_file(db_session, normal_user.id, file_size=2000)
        quarantined = _make_media_file(db_session, normal_user.id, file_size=4000)
        now = datetime.now(UTC)
        trashed.deleted_at = now
        trashed.purge_after = now + timedelta(days=30)
        trashed.trash_origin = TRASH_ORIGIN_USER
        quarantined.is_quarantined = True
        db_session.commit()

        stats = get_file_stats(db_session)

        assert stats["total"] == 3
        assert stats["total_size"] == 7000
        assert stats["trashed_files"] == 1
        assert stats["trashed_bytes"] == 2000

    def test_status_breakdown_counts(self, db_session, normal_user, isolated_file_tables):
        _make_media_file(db_session, normal_user.id, status="pending")
        _make_media_file(db_session, normal_user.id, status="processing")
        _make_media_file(db_session, normal_user.id, status="completed")
        _make_media_file(db_session, normal_user.id, status="completed")
        _make_media_file(db_session, normal_user.id, status="error")

        assert get_file_stats(db_session, include_status_breakdown=True)["by_status"] == {
            "pending": 1,
            "processing": 1,
            "completed": 2,
            "error": 1,
        }
        assert "by_status" not in get_file_stats(db_session)  # default omits it

    def test_segment_and_speaker_counts_reflect_new_rows(
        self, db_session, normal_user, isolated_file_tables
    ):
        media_file = _make_media_file(db_session, normal_user.id)

        assert get_file_stats(db_session)["segments"] == 0
        assert get_file_stats(db_session)["speakers"] == 0

        speaker = Speaker(
            uuid=uuid_pkg.uuid4(),
            name="SPEAKER_00",
            user_id=normal_user.id,
            media_file_id=media_file.id,
        )
        db_session.add(speaker)
        db_session.commit()
        db_session.refresh(speaker)

        db_session.add_all(
            [
                TranscriptSegment(
                    uuid=uuid_pkg.uuid4(),
                    media_file_id=media_file.id,
                    speaker_id=speaker.id,
                    start_time=0.0,
                    end_time=1.0,
                    text="one",
                ),
                TranscriptSegment(
                    uuid=uuid_pkg.uuid4(),
                    media_file_id=media_file.id,
                    speaker_id=speaker.id,
                    start_time=1.0,
                    end_time=2.0,
                    text="two",
                ),
            ]
        )
        db_session.commit()

        after = get_file_stats(db_session)

        assert after["segments"] == 2
        assert after["speakers"] == 1


# ---------------------------------------------------------------------------
# get_task_stats / get_recent_tasks / get_file_timing_stats
# ---------------------------------------------------------------------------


class TestGetTaskStats:
    def test_empty_task_table_reports_all_zeros(self, db_session, isolated_task_table):
        result = get_task_stats(db_session)

        assert result == {
            "total": 0,
            "pending": 0,
            "running": 0,
            "completed": 0,
            "failed": 0,
            "success_rate": 0,
            "avg_processing_time": 0,
        }

    def test_counts_success_rate_and_avg_processing_time(
        self, db_session, normal_user, isolated_task_table
    ):
        now = datetime.now(UTC)

        _make_task(
            db_session,
            normal_user.id,
            status=TASK_STATUS_COMPLETED,
            created_at=now - timedelta(seconds=300),
            completed_at=now - timedelta(seconds=200),  # 100s
        )
        _make_task(
            db_session,
            normal_user.id,
            status=TASK_STATUS_COMPLETED,
            created_at=now - timedelta(seconds=600),
            completed_at=now - timedelta(seconds=300),  # 300s
        )
        _make_task(db_session, normal_user.id, status=TASK_STATUS_PENDING)
        _make_task(db_session, normal_user.id, status=TASK_STATUS_IN_PROGRESS)
        _make_task(db_session, normal_user.id, status=TASK_STATUS_FAILED)

        result = get_task_stats(db_session)

        assert result["total"] == 5
        assert result["pending"] == 1
        assert result["running"] == 1
        assert result["completed"] == 2
        assert result["failed"] == 1
        assert result["success_rate"] == 40.0  # 2/5 * 100
        assert result["avg_processing_time"] == 200.0  # mean(100, 300)

    def test_a_completed_task_with_no_timestamps_is_excluded_from_the_average(
        self, db_session, normal_user, isolated_task_table
    ):
        """The AVG's own filter (completed_at/created_at not null) is narrower than the
        ``completed`` COUNT's filter (status alone) — a completed row with no timestamps
        must still count toward ``completed`` but not skew ``avg_processing_time``.
        """
        now = datetime.now(UTC)

        _make_task(
            db_session,
            normal_user.id,
            status=TASK_STATUS_COMPLETED,
            created_at=now - timedelta(seconds=120),
            completed_at=now - timedelta(seconds=20),  # 100s
        )
        # completed_at explicitly left NULL — must not raise and must not count in the avg.
        timeless = Task(
            id=f"stats-fixture-task-{uuid_pkg.uuid4().hex[:12]}",
            user_id=normal_user.id,
            task_type="transcription",
            status=TASK_STATUS_COMPLETED,
            created_at=now,
            completed_at=None,
        )
        db_session.add(timeless)
        db_session.commit()

        result = get_task_stats(db_session)

        assert result["completed"] == 2
        assert result["avg_processing_time"] == 100.0


class TestGetRecentTasks:
    def test_orders_by_created_at_descending_and_respects_limit(
        self, db_session, normal_user, isolated_task_table
    ):
        now = datetime.now(UTC)

        t_old = _make_task(
            db_session, normal_user.id, status="completed", created_at=now - timedelta(minutes=10)
        )
        t_mid = _make_task(
            db_session, normal_user.id, status="completed", created_at=now - timedelta(minutes=5)
        )
        t_new = _make_task(db_session, normal_user.id, status="pending", created_at=now)

        result = get_recent_tasks(db_session, limit=2)

        assert [r["id"] for r in result] == [t_new.id, t_mid.id]
        assert t_old.id not in [r["id"] for r in result]

    def test_elapsed_time_uses_completed_at_when_present(
        self, db_session, normal_user, isolated_task_table
    ):
        now = datetime.now(UTC)

        _make_task(
            db_session,
            normal_user.id,
            status="completed",
            created_at=now - timedelta(seconds=500),
            completed_at=now - timedelta(seconds=200),  # exactly 300s elapsed
        )

        result = get_recent_tasks(db_session, limit=10)

        assert len(result) == 1
        assert result[0]["elapsed"] == 300
        assert result[0]["status"] == "completed"
        assert result[0]["type"] == "transcription"
        assert result[0]["created_at"] is not None

    def test_elapsed_time_falls_back_to_now_when_not_completed(
        self, db_session, normal_user, isolated_task_table
    ):
        now = datetime.now(UTC)

        _make_task(
            db_session, normal_user.id, status="pending", created_at=now - timedelta(seconds=42)
        )

        result = get_recent_tasks(db_session, limit=10)

        assert len(result) == 1
        # computed against "now" inside the function, which runs a beat after ours
        assert 40 <= result[0]["elapsed"] <= 50


class TestGetFileTimingStats:
    def test_only_completed_transcription_tasks_count(
        self, db_session, normal_user, isolated_task_table
    ):
        now = datetime.now(UTC)

        _make_task(
            db_session,
            normal_user.id,
            task_type="transcription",
            status=TASK_STATUS_COMPLETED,
            created_at=now - timedelta(seconds=300),
            completed_at=now - timedelta(seconds=240),  # 60s
        )
        _make_task(
            db_session,
            normal_user.id,
            task_type="transcription",
            status=TASK_STATUS_COMPLETED,
            created_at=now - timedelta(seconds=600),
            completed_at=now - timedelta(seconds=480),  # 120s
        )
        _make_task(
            db_session,
            normal_user.id,
            task_type="transcription",
            status=TASK_STATUS_COMPLETED,
            created_at=now - timedelta(seconds=900),
            completed_at=now - timedelta(seconds=720),  # 180s
        )
        # Excluded: wrong task_type.
        _make_task(
            db_session,
            normal_user.id,
            task_type="summarization",
            status=TASK_STATUS_COMPLETED,
            created_at=now - timedelta(seconds=100),
            completed_at=now,
        )
        # Excluded: not completed.
        _make_task(
            db_session, normal_user.id, task_type="transcription", status=TASK_STATUS_PENDING
        )
        # Excluded: completed but no completed_at.
        _make_task(
            db_session,
            normal_user.id,
            task_type="transcription",
            status=TASK_STATUS_COMPLETED,
            completed_at=None,
        )

        result = get_task_and_timing_stats(db_session)[1]

        assert result["files"] == 3
        assert result["avg_secs"] == 120
        assert result["min_secs"] == 60
        assert result["max_secs"] == 180
        assert result["avg_mins"] == 2.0

    def test_empty_reports_zeros(self, db_session, isolated_task_table):
        result = get_task_and_timing_stats(db_session)[1]

        assert result == {"files": 0, "avg_secs": 0, "min_secs": 0, "max_secs": 0, "avg_mins": 0}


# ---------------------------------------------------------------------------
# get_throughput_stats
# ---------------------------------------------------------------------------


class TestGetThroughputStats:
    def test_counts_and_rates_reflect_newly_completed_files(
        self, db_session, normal_user, isolated_file_tables
    ):
        now = datetime.now(UTC)

        # last_1h AND last_3h
        _make_media_file(db_session, normal_user.id, completed_at=now - timedelta(minutes=30))
        _make_media_file(db_session, normal_user.id, completed_at=now - timedelta(minutes=45))
        # last_3h only
        _make_media_file(db_session, normal_user.id, completed_at=now - timedelta(hours=2))
        # neither window
        _make_media_file(db_session, normal_user.id, completed_at=now - timedelta(hours=4))

        assert get_throughput_and_eta(db_session)[0] == {
            "total_completed": 4,
            "last_1h": 2,
            "last_3h": 3,
            "rate_1h": 2,
            "rate_3h": 1.0,  # 3 / 3.0
        }

    def test_non_completed_files_are_never_counted(
        self, db_session, normal_user, isolated_file_tables
    ):
        now = datetime.now(UTC)

        pending = _make_media_file(db_session, normal_user.id, status="pending")
        pending.completed_at = now  # a completed_at with the "wrong" status must not count
        db_session.commit()

        assert get_throughput_and_eta(db_session)[0] == {
            "total_completed": 0,
            "last_1h": 0,
            "last_3h": 0,
            "rate_1h": 0,
            "rate_3h": 0,
        }


# ---------------------------------------------------------------------------
# get_processing_eta — shadowed live-DB test plus fake-session branch tests
# ---------------------------------------------------------------------------


class TestGetProcessingEta:
    def test_remaining_and_rate_reflect_newly_added_files(
        self, db_session, normal_user, isolated_file_tables
    ):
        now = datetime.now(UTC)

        for _ in range(3):
            _make_media_file(db_session, normal_user.id, completed_at=now - timedelta(minutes=10))
        for _ in range(4):
            _make_media_file(db_session, normal_user.id, status="pending", file_size=100)
        for _ in range(3):
            _make_media_file(db_session, normal_user.id, status="processing", file_size=100)
        # Excluded: zero file_size, and a completed file (wrong status for "remaining").
        _make_media_file(db_session, normal_user.id, status="pending", file_size=0)
        _make_media_file(db_session, normal_user.id, status="completed", file_size=100)

        result = get_throughput_and_eta(db_session)[1]

        assert result["remaining"] == 7  # 4 pending + 3 processing, all with file_size > 0
        assert result["files_per_hour"] == 1.0  # 3 completed in the 3h window / 3.0
        assert result["hours_remaining"] == 7.0  # 7 / 1.0
        assert result["est_completion"] is not None

    # -- pure arithmetic branches: exact results, independent of any database --

    def test_zero_recent_throughput_yields_no_eta(self):

        result = eta_from_counts(0, 12)  # completed_3h=0, remaining=12

        assert result == {
            "remaining": 12,
            "files_per_hour": 0,
            "hours_remaining": None,
            "est_completion": None,
        }

    def test_positive_throughput_computes_hours_remaining_and_est_completion(self):

        before = datetime.now(UTC)
        result = eta_from_counts(9, 18)  # completed_3h=9 -> files_per_hour = 3.0
        after = datetime.now(UTC)

        assert result["remaining"] == 18
        assert result["files_per_hour"] == 3.0
        assert result["hours_remaining"] == 6.0  # 18 / 3.0

        assert result["est_completion"] is not None
        completion = datetime.fromisoformat(result["est_completion"])
        assert before + timedelta(hours=5.99) <= completion <= after + timedelta(hours=6.01)

    def test_zero_remaining_with_throughput_still_reports_zero_hours(self):

        result = eta_from_counts(6, 0)  # completed_3h=6 -> files_per_hour=2.0, remaining=0

        assert result["remaining"] == 0
        assert result["files_per_hour"] == 2.0
        assert result["hours_remaining"] == 0.0
        assert result["est_completion"] is not None


# ---------------------------------------------------------------------------
# get_queue_depths — no DB. Backed by app.core.celery_metrics.queue_snapshot
# (issue #892), so these patch app.core.redis.get_redis (imported inside that
# function, which is why monkeypatch.setattr works despite the lru_cache) and
# drive a fake pipeline rather than patching app.core.celery.celery_app, which
# this code no longer touches at all.
# ---------------------------------------------------------------------------


class _FakeQueueDepthsPipeline:
    """Minimal double for a redis-py Pipeline: records each command in order."""

    def __init__(self, llen_map: dict[str, int], unacked_values: list):
        self.commands: list[tuple[str, str]] = []
        self._llen_map = llen_map
        self._unacked_values = unacked_values

    def llen(self, key):
        self.commands.append(("llen", key))
        return self

    def lindex(self, key, index):
        self.commands.append(("lindex", key))
        return self

    def hgetall(self, key):
        self.commands.append(("hgetall", key))
        return self

    def zrange(self, key, start, end, withscores=False):
        self.commands.append(("zrange", key))
        return self

    def execute(self) -> list[int | list | dict | None]:
        # A real redis-py pipeline's execute() is genuinely heterogeneous: each command
        # answers with its own type (LLEN -> int, LINDEX -> None on an empty list,
        # HGETALL -> dict, ZRANGE -> list of
        # (tag, delivery time) pairs). Every entry here was delivered just now.
        unacked = {f"tag-{i}": value for i, value in enumerate(self._unacked_values)}
        results: list[int | list | dict | None] = []
        for cmd, key in self.commands:
            if cmd == "llen":
                results.append(self._llen_map.get(key, 0))
            elif cmd == "lindex":
                results.append(None)
            elif cmd == "hgetall":
                results.append(unacked)
            else:
                results.append([(tag, time.time()) for tag in unacked])
        return results


class _FakeQueueDepthsRedis:
    def __init__(
        self,
        llen_map: dict[str, int] | None = None,
        unacked_values: list | None = None,
        broken: bool = False,
    ):
        self._llen_map = llen_map or {}
        self._unacked_values = unacked_values or []
        self._broken = broken

    def pipeline(self, transaction=False):
        if self._broken:
            raise RedisConnectionError("redis unreachable")
        return _FakeQueueDepthsPipeline(self._llen_map, self._unacked_values)


class TestGetQueueDepths:
    def test_reports_pending_per_queue_and_a_total(self, monkeypatch):
        llen_map = {q: i for i, q in enumerate(CeleryQueues.ALL, start=1)}
        fake = _FakeQueueDepthsRedis(llen_map=llen_map)
        monkeypatch.setattr("app.core.redis.get_request_redis", lambda: fake)

        result = get_queue_depths()

        assert result is not None
        for q, n in llen_map.items():
            assert result[q] == n
        assert result["total"] == sum(llen_map.values())

    def test_a_task_at_a_non_default_priority_is_still_counted(self, monkeypatch):
        """The whole point of #892: a bare LLEN misses this; get_queue_depths must not."""
        from kombu.transport.redis import Channel

        key = f"{CeleryQueues.GPU}{Channel.sep}7"
        fake = _FakeQueueDepthsRedis(llen_map={key: 4})
        monkeypatch.setattr("app.core.redis.get_request_redis", lambda: fake)

        result = get_queue_depths()

        assert result is not None
        assert result[CeleryQueues.GPU] == 4

    def test_the_returned_value_is_pending_plus_reserved(self, monkeypatch):
        """The autoscaler inversion this lane fixes: a queue holding only
        in-flight (reserved) work must not read as empty.
        """
        import json

        unacked = [json.dumps([{}, CeleryQueues.GPU, CeleryQueues.GPU])]
        fake = _FakeQueueDepthsRedis(llen_map={CeleryQueues.GPU: 2}, unacked_values=unacked)
        monkeypatch.setattr("app.core.redis.get_request_redis", lambda: fake)

        result = get_queue_depths()

        assert result is not None
        assert result[CeleryQueues.GPU] == 3  # 2 pending + 1 reserved

    def test_a_broker_error_reports_the_depths_as_unknown_not_zero(self, monkeypatch):
        fake = _FakeQueueDepthsRedis(broken=True)
        monkeypatch.setattr("app.core.redis.get_request_redis", lambda: fake)

        assert get_queue_depths() is None


# ---------------------------------------------------------------------------
# get_models_info — no DB, patches app.core.config.settings
# ---------------------------------------------------------------------------


class TestGetModelsInfo:
    def test_whisper_and_diarization_entries_are_always_present(self, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "WHISPER_MODEL", "large-v3-test")
        monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", False)
        monkeypatch.setattr(settings, "LLM_PROVIDER", "")

        result = get_models_info(MagicMock())

        assert result["whisper"] == {
            "name": "large-v3-test",
            "description": "Whisper large-v3-test",
            "purpose": "Speech Recognition & Transcription",
        }
        assert result["diarization"]["purpose"] == "Speaker Identification & Segmentation"
        assert "pyannote" in result["diarization"]["name"]
        assert "search_embedding" not in result
        assert "llm" not in result

    def test_neural_search_entry_uses_the_short_model_name(self, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", True)
        monkeypatch.setattr(
            "app.services.search.settings_service.get_search_embedding_model",
            lambda db=None: "sentence-transformers/all-MiniLM-L6-v2",
        )

        result = get_models_info(MagicMock())

        assert result["search_embedding"]["name"] == "all-MiniLM-L6-v2"
        assert "sentence-transformers/all-MiniLM-L6-v2" in result["search_embedding"]["description"]
        assert result["search_embedding"]["purpose"] == "Semantic Search & Vector Embeddings"

    def test_neural_search_falls_back_to_settings_when_the_db_lookup_fails(self, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", True)
        monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_MODEL", "fallback/model")

        def _boom(db=None):
            raise OperationalError("SELECT 1", {}, Exception("db unavailable"))

        monkeypatch.setattr(
            "app.services.search.settings_service.get_search_embedding_model", _boom
        )

        result = get_models_info(MagicMock())

        assert result["search_embedding"]["name"] == "model"
        assert "fallback/model" in result["search_embedding"]["description"]

    def test_no_neural_search_entry_when_disabled(self, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", False)

        result = get_models_info(MagicMock())

        assert "search_embedding" not in result

    def test_llm_entry_reads_the_provider_specific_model_name(self, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", False)
        monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
        monkeypatch.setattr(settings, "OPENAI_MODEL_NAME", "gpt-4o")

        result = get_models_info(MagicMock())

        assert result["llm"] == {
            "name": "gpt-4o",
            "description": "Openai LLM Provider",
            "purpose": "Summarization & Speaker Identification",
        }

    def test_llm_entry_falls_back_to_user_configured_when_the_model_name_is_blank(
        self, monkeypatch
    ):
        from app.core.config import settings

        monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", False)
        monkeypatch.setattr(settings, "LLM_PROVIDER", "anthropic")
        monkeypatch.setattr(settings, "ANTHROPIC_MODEL_NAME", "")

        result = get_models_info(MagicMock())

        assert result["llm"]["name"] == "User-configured"
        assert result["llm"]["description"] == "Anthropic LLM Provider"

    def test_no_llm_entry_when_provider_is_unset(self, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", False)
        monkeypatch.setattr(settings, "LLM_PROVIDER", "")

        result = get_models_info(MagicMock())

        assert "llm" not in result


class TestFormatBytes:
    """``format_bytes`` used to be duplicated (byte-for-byte identical behavior)
    in ``api/endpoints/system/admin.py`` and ``tasks/system/utility.py``; both now import this
    one implementation. These pin the output for representative values AND that
    both former call sites really do import the same function object, so a
    future re-duplication would be caught here rather than by drift.
    """

    @pytest.mark.parametrize(
        ("byte_count", "expected"),
        [
            (0, "0.00 B"),
            (1023, "1023.00 B"),
            (1024, "1.00 KB"),
            (1024 * 1024, "1.00 MB"),
            (5 * 1024**3, "5.00 GB"),
        ],
    )
    def test_representative_values(self, byte_count, expected):
        assert format_bytes(byte_count) == expected

    def test_admin_endpoint_module_imports_the_same_function(self):
        from app.api.endpoints.system import admin_system_metrics

        assert admin_system_metrics.format_bytes is format_bytes

    def test_gpu_stats_module_imports_the_same_function(self):
        from app.services.system import gpu_stats

        assert gpu_stats.format_bytes is format_bytes


# ---------------------------------------------------------------------------
# table_row_counts / consolidated statements (issue #1337 A1, A2)
# ---------------------------------------------------------------------------


class TestTableRowCounts:
    def test_small_tables_are_counted_exactly(self, db_session, normal_user, isolated_file_tables):
        for _ in range(3):
            _make_media_file(db_session, normal_user.id)

        assert table_row_counts(db_session, MediaFile)[0] == (3, False)

    def test_a_large_table_reports_the_planner_estimate_and_says_so(
        self, db_session, normal_user, isolated_file_tables
    ):
        for _ in range(3):
            _make_media_file(db_session, normal_user.id)
        db_session.execute(text("ANALYZE media_file"))

        # exact_below=1 makes a 3-row table "large": the estimate (reltuples) must be used.
        count, estimated = table_row_counts(db_session, MediaFile, exact_below=1)[0]

        assert (count, estimated) == (3, True)

    def test_a_never_analyzed_table_falls_back_to_the_exact_count(
        self, db_session, normal_user, isolated_file_tables
    ):
        # reltuples is -1 before the first vacuum/analyze; that must not be reported as a count.
        _make_media_file(db_session, normal_user.id)

        assert table_row_counts(db_session, MediaFile, exact_below=0)[0] == (1, False)

    def test_two_small_tables_are_counted_independently(
        self, db_session, normal_user, isolated_file_tables
    ):
        # A cross join of the two counts would multiply them (2 files x 3 speakers = 6).
        for _ in range(2):
            media_file = _make_media_file(db_session, normal_user.id)
        for i in range(3):
            db_session.add(
                Speaker(
                    uuid=uuid_pkg.uuid4(),
                    name=f"S{i}",
                    user_id=normal_user.id,
                    media_file_id=media_file.id,
                )
            )
        db_session.commit()

        assert table_row_counts(db_session, MediaFile, Speaker) == [(2, False), (3, False)]

    def test_the_large_path_issues_no_count_scan(
        self, db_session, normal_user, isolated_file_tables
    ):
        from tests.query_budget import count_statements

        _make_media_file(db_session, normal_user.id)
        db_session.execute(text("ANALYZE media_file"))

        with count_statements(db_session.connection()) as log:
            table_row_counts(db_session, MediaFile, exact_below=1)[0]

        assert not log.matching(r"count\("), log.describe()
        assert log.count == 1


class TestConsolidatedStatements:
    def test_task_status_counts_and_timing_come_from_one_statement(
        self, db_session, isolated_task_table
    ):
        from tests.query_budget import count_statements

        with count_statements(db_session.connection()) as log:
            get_task_and_timing_stats(db_session)

        assert log.count == 1, log.describe()

    def test_throughput_and_eta_come_from_one_statement(self, db_session, isolated_file_tables):
        from tests.query_budget import count_statements

        with count_statements(db_session.connection()) as log:
            get_throughput_and_eta(db_session)

        assert log.count == 1, log.describe()
