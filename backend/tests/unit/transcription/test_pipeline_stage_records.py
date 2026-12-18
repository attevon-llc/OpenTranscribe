"""Persisted stage records (issue #1171): buffer, flush, engine mapping, waterfall query.

Redis is replaced by a small in-memory stand-in that honours the one property the design
relies on, a ``MULTI``/``EXEC`` pipeline running its commands as a unit. The database tests use
the savepoint-isolated ``db_session`` and need Postgres (``scripts/test/run-backend-tests.sh
--throwaway-db``).
"""

from __future__ import annotations

import uuid as uuid_pkg
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.core import stage_records
from app.core import stage_timing
from app.models.media import MediaFile
from app.models.pipeline_stage_record import PipelineStageRecord
from app.services.transcription import pipeline_stage_record_service as svc
from app.services.transcription import pipeline_timing_queries as queries

pytestmark = pytest.mark.unit


class _FakePipeline:
    def __init__(self, store: dict[str, list[str]]) -> None:
        self._store = store
        self._ops: list = []

    def rpush(self, key, *values):
        self._ops.append(lambda: self._store.setdefault(key, []).extend(values))
        return self

    def ltrim(self, key, start, end):
        def run():
            items = self._store.get(key, [])
            self._store[key] = items[start:] if start < 0 else items[start : end + 1]

        self._ops.append(run)
        return self

    def expire(self, key, seconds):
        self._ops.append(lambda: None)
        return self

    def lrange(self, key, start, end):
        self._ops.append(lambda: list(self._store.get(key, [])))
        return self

    def delete(self, key):
        self._ops.append(lambda: int(self._store.pop(key, None) is not None))
        return self

    def execute(self):
        return [op() for op in self._ops]


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, list[str]] = {}

    def pipeline(self, transaction: bool = True):
        assert transaction, "the buffer must be written and taken in MULTI/EXEC"
        return _FakePipeline(self.store)


@pytest.fixture
def fake_redis():
    redis = _FakeRedis()
    with patch.object(stage_records, "get_redis", lambda: redis):
        yield redis


@contextmanager
def _yield_session(db):
    yield db


@pytest.fixture
def media_file(db_session, normal_user):
    mf = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=normal_user.id,
        filename="stage_records.mp3",
        storage_path=f"stage_records/{uuid_pkg.uuid4()}.mp3",
        file_size=2048,
        content_type="audio/mpeg",
        duration=600.0,
    )
    db_session.add(mf)
    db_session.commit()
    db_session.refresh(mf)
    return mf


def _rows(db, file_id):
    return list(
        db.execute(
            select(PipelineStageRecord)
            .where(PipelineStageRecord.file_id == file_id)
            .order_by(PipelineStageRecord.started_at, PipelineStageRecord.id)
        ).scalars()
    )


def test_records_written_once_per_stage(fake_redis, db_session, media_file):
    task_id = f"task-{uuid_pkg.uuid4().hex[:10]}"
    for name, seconds in (("preprocess", 1.5), ("asr", 30.0), ("diarization", 12.25)):
        stage_timing.record(name, seconds, "success", task_id=task_id)

    with patch.object(svc, "session_scope", lambda: _yield_session(db_session)):
        first = svc.persist_stage_records(task_id, media_file.id)
        second = svc.persist_stage_records(task_id, media_file.id)

    assert (first, second) == (3, 0)
    rows = _rows(db_session, media_file.id)
    assert sorted(r.stage for r in rows) == ["asr", "diarization", "preprocess"]
    assert {r.source for r in rows} == {"python"}
    asr = next(r for r in rows if r.stage == "asr")
    assert asr.duration_ms == 30000
    assert asr.audio_seconds == 600.0  # the file's duration, for a stage with a realtime factor
    assert next(r for r in rows if r.stage == "preprocess").audio_seconds is None


def test_stage_name_is_from_the_fixed_set(fake_redis):
    stage_timing.record("not_a_stage", 1.0, "success", task_id="t")
    stage_timing.record("embed", 1.0, "success", task_id="t")  # an engine name, kept as is

    got = [r.stage for r in stage_records.take("t")]

    assert got == ["other", "embed"]


def test_a_run_with_no_task_id_is_not_buffered(fake_redis):
    stage_timing.record("asr", 1.0, "success")

    assert fake_redis.store == {}


def test_a_bound_task_id_reaches_the_buffer(fake_redis):
    with stage_timing.bind(task_id="bound-task"), stage_timing.stage("asr", device="gpu"):
        pass

    (rec,) = stage_records.take("bound-task")
    assert (rec.stage, rec.device, rec.outcome) == ("asr", "gpu", "success")


def test_a_failed_stage_is_recorded_as_a_failure(fake_redis):
    with pytest.raises(RuntimeError), stage_timing.stage("asr", task_id="t"):
        raise RuntimeError("boom")

    (rec,) = stage_records.take("t")
    assert rec.outcome == "failure"


def test_an_unreachable_redis_never_breaks_a_stage():
    from redis.exceptions import ConnectionError as RedisConnectionError

    calls = []

    def broken():
        calls.append(1)
        raise RedisConnectionError("down")

    before = stage_timing._get_collectors().registry.get_sample_value(
        "pipeline_stage_total", {"stage": "asr", "outcome": "success"}
    )
    with patch.object(stage_records, "get_redis", broken):
        stage_timing.record("asr", 1.0, "success", task_id="t")  # must not raise

    assert calls == [1], "the buffer was tried"
    after = stage_timing._get_collectors().registry.get_sample_value(
        "pipeline_stage_total", {"stage": "asr", "outcome": "success"}
    )
    assert after == (before or 0.0) + 1, "the metric was still observed"


def test_the_buffer_is_capped(fake_redis):
    for _ in range(stage_records.MAX_ENTRIES + 5):
        stage_timing.record("asr", 0.1, "success", task_id="t")

    assert len(stage_records.take("t")) == stage_records.MAX_ENTRIES


_ENGINE_TIMINGS = {
    "seconds": {"asr": 20.0, "queue": 0.5, "decode": 2.0, "diarization": 30.0, "mystery": 1.0},
    "transfer": {"h2d_bytes": 1000, "d2h_bytes": 50, "pcie_copies": 7, "upstream_h2d_bytes": 9},
    "decode": {"first_audio_s": 0.25, "bytes_read": 4096, "object_bytes": 8192},
}


def test_engine_timings_become_records():
    recs = svc.engine_stage_records(
        _ENGINE_TIMINGS, 3600.0, started_at=1000.0, engine_version="0.8.0"
    )

    by_stage = {r.stage: r for r in recs}
    assert [r.stage for r in recs] == ["queue", "decode", "asr", "diarization", "other"]
    assert {r.source for r in recs} == {"engine"}
    assert by_stage["decode"].extra == {
        "decode": _ENGINE_TIMINGS["decode"],
        "engine_version": "0.8.0",
    }
    # Transfers are per job: they sit on the device stage that ran longest, and say so.
    assert by_stage["diarization"].extra == {
        "transfer": _ENGINE_TIMINGS["transfer"],
        "scope": "job",
        "engine_version": "0.8.0",
    }
    assert "transfer" not in (by_stage["asr"].extra or {})
    assert by_stage["asr"].audio_seconds == 3600.0
    assert by_stage["decode"].audio_seconds is None
    assert (by_stage["asr"].device, by_stage["queue"].device) == ("gpu", None)
    assert by_stage["diarization"].duration_ms == 30000
    assert {r.started_at for r in recs} == {1000.0}


@pytest.mark.parametrize("seconds", [-1.0, float("nan"), float("inf"), "x", None])
def test_a_bad_engine_duration_is_dropped(seconds):
    recs = svc.engine_stage_records(
        {"seconds": {"asr": seconds, "decode": 1.0}}, None, started_at=0.0
    )

    assert [r.stage for r in recs] == ["decode"]


def test_engine_records_flush_with_the_python_ones(fake_redis, db_session, media_file):
    stage_timing.record("asr", 2.0, "success", task_id="t")
    svc.record_engine_timings("t", _ENGINE_TIMINGS, 600.0, started_at=1000.0)

    with patch.object(svc, "session_scope", lambda: _yield_session(db_session)):
        assert svc.persist_stage_records("t", media_file.id) == 6

    rows = _rows(db_session, media_file.id)
    assert sorted(r.source for r in rows) == ["engine"] * 5 + ["python"]
    transfer_row = next(r for r in rows if r.extra and "transfer" in r.extra)
    assert transfer_row.extra["transfer"]["h2d_bytes"] == 1000


def test_rtf_is_null_without_audio_seconds(db_session, media_file):
    now = datetime.now(UTC)
    queries.insert_stage_records(
        db_session,
        [
            {
                "task_id": "t",
                "file_id": media_file.id,
                "stage": stage,
                "source": "python",
                "started_at": now,
                "duration_ms": 2000,
                "outcome": "success",
                "device": None,
                "audio_seconds": audio,
                "extra": None,
            }
            for stage, audio in (("preprocess", None), ("asr", 600.0))
        ],
    )

    page = queries.stage_waterfall_page(db_session, media_file.id, after=None, limit=10)

    by_stage = {row[0].stage: row.rtf for row in page}
    assert by_stage["preprocess"] is None
    assert by_stage["asr"] == pytest.approx(300.0)  # 600 s of audio in 2 s


def test_a_zero_duration_has_no_rtf_not_a_division_error(db_session, media_file):
    queries.insert_stage_records(
        db_session,
        [
            {
                "task_id": "t",
                "file_id": media_file.id,
                "stage": "asr",
                "source": "python",
                "started_at": datetime.now(UTC),
                "duration_ms": 0,
                "outcome": "success",
                "device": None,
                "audio_seconds": 10.0,
                "extra": None,
            }
        ],
    )

    (row,) = queries.stage_waterfall_page(db_session, media_file.id, after=None, limit=10)

    assert row.rtf is None


def test_the_waterfall_is_keyset_paged_without_gaps_or_repeats(db_session, media_file):
    same_instant = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)  # ties are broken by id
    queries.insert_stage_records(
        db_session,
        [
            {
                "task_id": "t",
                "file_id": media_file.id,
                "stage": "asr",
                "source": "python",
                "started_at": same_instant,
                "duration_ms": 10 + i,
                "outcome": "success",
                "device": None,
                "audio_seconds": None,
                "extra": None,
            }
            for i in range(5)
        ],
    )

    seen: list[int] = []
    after = None
    for _ in range(10):
        page = queries.stage_waterfall_page(db_session, media_file.id, after=after, limit=2)
        if not page:
            break
        seen += [row[0].duration_ms for row in page]
        last = page[-1][0]
        after = (last.started_at, last.id)

    assert seen == [10, 11, 12, 13, 14]
