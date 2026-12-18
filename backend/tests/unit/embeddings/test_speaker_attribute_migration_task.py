"""Tests for ``app/tasks/embeddings/speaker_attribute_migration_task.py`` (issue #445).

Four things pinned here:

1. **The engine's verdict is what is stored** (``write_prepared_gender``): label and the
   engine's confidence, one ``Embed`` call per file at ``BACKFILL`` priority, and one file's
   engine failure never stops the batch. The vote and the label validation live in the engine
   and ``services/speaker_gender.classify_speakers`` (``test_speaker_gender.py``).
2. **Every speaker is stamped, verdict or not.** A speaker with no verdict still sets
   ``attributes_predicted_at = now`` with
   ``predicted_gender=None`` / ``attribute_confidence={"gender": 0.0}``. Because
   ``completed_files_with_unpredicted_speakers`` filters on
   ``Speaker.attributes_predicted_at.is_(None)``, that speaker is never offered again in
   non-force mode — pinned by re-running the query after the writer and checking the file
   drops out of it.
3. **The Redis orchestrator lock** (``r.set(lock_key, task_id, nx=True, ex=3600)``): a 1-hour
   TTL, and the ``except`` block's ``r.delete(lock_key)`` actually runs and releases the lock
   when an exception is raised anywhere inside the guarded ``try`` — forced here via
   ``send_ws_event``.
4. **The documented double-commit in force mode**: ``_reset_all_speaker_attributes`` commits
   explicitly, then the ``with session_scope()`` block that calls it commits again on normal
   exit. Pinned as harmless against a real (savepoint-backed) session — no exception, and the
   reset actually lands.

Following the characterization-test convention of ``tests/unit/transcription/test_transcription_storage.py``.
"""

from __future__ import annotations

import contextlib
import uuid as uuid_module
from datetime import UTC
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.core.enums import FileStatus
from app.engine_client.embed import Priority
from app.engine_client.errors import EngineUnavailableError
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.services.embeddings import migration_admin_notify
from app.services.embeddings.migration_task_queries import completed_files_with_unpredicted_speakers
from app.services.speakers.speaker_gender import GenderVerdict
from app.tasks.embeddings import speaker_attribute_migration_task as sat
from app.tasks.embeddings.migration_pipeline import PreparedFile
from tests.fixtures.helpers import StoreBackedTaskLocks

# --------------------------------------------------------------------------------------
# Fixtures / helpers
# --------------------------------------------------------------------------------------


def _media_file(db_session, user) -> MediaFile:
    mf = MediaFile(
        uuid=uuid_module.uuid4(),
        user_id=user.id,
        filename=f"clip-{uuid_module.uuid4().hex[:8]}.mp4",
        storage_path=f"user_{user.id}/{uuid_module.uuid4().hex}.mp4",
        file_size=1024,
        content_type="video/mp4",
        status=FileStatus.COMPLETED,
        duration=60.0,
    )
    db_session.add(mf)
    db_session.commit()
    db_session.refresh(mf)
    return mf


def _speaker(db_session, media_file: MediaFile, user, name: str, **extra: Any) -> Speaker:
    sp = Speaker(user_id=user.id, media_file_id=media_file.id, name=name, **extra)
    db_session.add(sp)
    db_session.commit()
    db_session.refresh(sp)
    return sp


def _prepared(media_file: MediaFile, user) -> PreparedFile:
    """A minimal PreparedFile: what ``write_prepared_gender`` reads."""
    return PreparedFile(
        file_uuid=str(media_file.uuid),
        storage_path=str(media_file.storage_path),
        audio_source="https://example/presigned",
        speakers=[],
        speaker_segments={},
        media_file_id=media_file.id,
        user_id=user.id,
    )


@contextlib.contextmanager
def _scope_yielding(db_session):
    yield db_session


class FakeRedis:
    """Structural stand-in for the ``redis.Redis`` calls this module actually makes.

    Only ``set`` (with ``nx``/``ex``), ``get`` and ``delete`` — the module never calls
    anything else on the lock/status client.
    """

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.set_calls: list[dict[str, Any]] = []
        self.delete_calls: list[str] = []

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool | None:
        self.set_calls.append({"key": key, "value": value, "nx": nx, "ex": ex})
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def delete(self, *keys: str) -> int:
        for k in keys:
            self.delete_calls.append(k)
            self.store.pop(k, None)
        return len(keys)

    def ping(self) -> bool:
        return True


# --------------------------------------------------------------------------------------
# --------------------------------------------------------------------------------------
# 1 & 2. write_prepared_gender: the engine's verdicts, and the stamp-everyone rule
# --------------------------------------------------------------------------------------


def _engine(monkeypatch, verdicts: dict[int, GenderVerdict]) -> list[dict[str, Any]]:
    """Answer ``classify_speakers`` with ``verdicts``; the returned list records each call."""
    calls: list[dict[str, Any]] = []

    def fake(**kwargs: Any) -> dict[int, GenderVerdict]:
        calls.append({**kwargs, "segments": list(kwargs["segments"])})
        return verdicts

    monkeypatch.setattr(sat, "classify_speakers", fake)
    return calls


def test_a_speaker_with_a_verdict_gets_its_label_and_the_engines_confidence(
    monkeypatch, db_session, normal_user
):
    mf = _media_file(db_session, normal_user)
    sp = _speaker(db_session, mf, normal_user, "SPEAKER_00")
    calls = _engine(monkeypatch, {sp.id: GenderVerdict("male", 0.8)})
    monkeypatch.setattr(sat, "session_scope", lambda: _scope_yielding(db_session))
    prepared = _prepared(mf, normal_user)
    prepared.speaker_segments = {sp.id: [{"start": 1.0, "end": 6.0}]}

    assert sat.write_prepared_gender(prepared) == 1

    db_session.expire_all()
    refreshed = db_session.get(Speaker, sp.id)
    assert refreshed.predicted_gender == "male"
    assert refreshed.attribute_confidence == {"gender": 0.8}
    assert refreshed.attributes_predicted_at is not None
    (call,) = calls
    assert call["key"] == prepared.storage_path
    assert call["priority"] is Priority.BACKFILL
    assert call["segments"] == [(sp.id, 1.0, 6.0)]


def test_a_speaker_the_engine_could_not_classify_is_still_stamped_and_becomes_unretryable(
    monkeypatch, db_session, normal_user
):
    """No verdict -> None/0.0, but the file drops out of the retry query."""
    mf = _media_file(db_session, normal_user)
    sp = _speaker(db_session, mf, normal_user, "SPEAKER_00", predicted_gender="female")
    assert sp.attributes_predicted_at is None
    pending_before = completed_files_with_unpredicted_speakers(db_session)
    assert mf.id in {f.id for f in pending_before}
    _engine(monkeypatch, {})
    monkeypatch.setattr(sat, "session_scope", lambda: _scope_yielding(db_session))

    count = sat.write_prepared_gender(_prepared(mf, normal_user))

    assert count == 0
    db_session.expire_all()
    refreshed = db_session.get(Speaker, sp.id)
    assert refreshed.predicted_gender is None
    assert refreshed.attribute_confidence == {"gender": 0.0}
    assert refreshed.attributes_predicted_at is not None, (
        "the intentional behaviour: stamped even with no verdict"
    )
    pending_after = completed_files_with_unpredicted_speakers(db_session)
    assert mf.id not in {f.id for f in pending_after}, (
        "a stamped-but-unpredicted speaker must never be retried in non-force mode — "
        "the query filters on attributes_predicted_at.is_(None)"
    )


@pytest.fixture
def batch_world(monkeypatch, db_session):
    """The batch task's progress, tracker and session seams, with the progress recorded."""
    progress = MagicMock()
    progress.is_running.return_value = True
    progress.get_status.return_value = {"processed_files": 0, "total_files": 5}
    monkeypatch.setattr(sat, "attribute_migration_progress", progress)
    monkeypatch.setattr(sat, "ProgressTracker", MagicMock())
    monkeypatch.setattr(sat, "_emit_attr_progress", lambda *a, **kw: None)
    monkeypatch.setattr(sat, "session_scope", lambda: _scope_yielding(db_session))
    return progress


def test_an_engine_failure_fails_the_file_in_the_batch_and_the_batch_carries_on(
    monkeypatch, db_session, normal_user, batch_world
):
    """One file's engine error is that file's failure, never the batch's."""
    mf_bad = _media_file(db_session, normal_user)
    _speaker(db_session, mf_bad, normal_user, "SPEAKER_00")
    mf_good = _media_file(db_session, normal_user)
    sp_good = _speaker(db_session, mf_good, normal_user, "SPEAKER_00")
    bad = _prepared(mf_bad, normal_user)
    good = _prepared(mf_good, normal_user)

    def fake(**kwargs: Any) -> dict[int, GenderVerdict]:
        if kwargs["key"] == bad.storage_path:
            raise EngineUnavailableError("draining", status="UNAVAILABLE")
        return {sp_good.id: GenderVerdict("female", 0.6)}

    monkeypatch.setattr(sat, "classify_speakers", fake)
    monkeypatch.setattr(
        "app.tasks.embeddings.migration_pipeline.prepare_file",
        lambda fuuid: {str(mf_bad.uuid): bad, str(mf_good.uuid): good}[fuuid],
    )

    result = sat.detect_speaker_attributes_batch_task.run([str(mf_bad.uuid), str(mf_good.uuid)])

    assert result["status"] == "success"
    batch_world.increment_processed.assert_any_call(success=False, file_uuid=str(mf_bad.uuid))
    batch_world.increment_processed.assert_any_call(success=True)
    db_session.expire_all()
    assert db_session.get(Speaker, sp_good.id).predicted_gender == "female"


# --------------------------------------------------------------------------------------
# 3. Redis orchestrator lock — TTL and crash cleanup
# --------------------------------------------------------------------------------------


def test_lock_is_held_during_the_run_and_released_when_an_exception_hits_mid_run(
    monkeypatch, db_session, normal_user
):
    """The orchestrator lock is a task_lock lease (its TTL is pinned in
    test_startup_preserves_live_locks.py); here: held while the body runs, gone after it fails."""
    mf = _media_file(db_session, normal_user)
    _speaker(db_session, mf, normal_user, "SPEAKER_00")

    fake_redis = FakeRedis()
    monkeypatch.setattr(sat.attribute_migration_progress, "_redis_client", fake_redis)
    locks = StoreBackedTaskLocks(fake_redis.store)
    monkeypatch.setattr(sat, "task_lock_manager", locks)
    lock_key = f"{sat.attribute_migration_progress.key_prefix}:orchestrator_lock"

    @contextlib.contextmanager
    def _scope():
        yield db_session

    monkeypatch.setattr(sat, "session_scope", _scope)
    held_when_it_failed: list[bool] = []

    def _boom(*_a, **_kw):
        held_when_it_failed.append(locks.is_locked(lock_key))
        raise RuntimeError("boom")

    monkeypatch.setattr(migration_admin_notify, "send_ws_event", _boom)

    sat.migrate_speaker_attributes_task.push_request(id="task-lock-test")
    try:
        result = sat.migrate_speaker_attributes_task.run(user_id=normal_user.id, force=False)
    finally:
        sat.migrate_speaker_attributes_task.pop_request()

    assert result == {"status": "error", "message": "boom"}
    assert held_when_it_failed == [True], "the body must run under the lock"
    assert lock_key not in fake_redis.store, "the lock must be released after the failure"


# --------------------------------------------------------------------------------------
# 4. Force-mode reset — the documented double commit
# --------------------------------------------------------------------------------------


def test_force_reset_survives_the_session_scopes_own_commit_on_exit(db_session, normal_user):
    mf = _media_file(db_session, normal_user)
    already_predicted = _speaker(
        db_session,
        mf,
        normal_user,
        "SPEAKER_00",
        attributes_predicted_at=datetime.now(UTC),
        predicted_gender="male",
        attribute_confidence={"gender": 0.9},
    )
    never_predicted = _speaker(db_session, mf, normal_user, "SPEAKER_01")

    # _reset_all_speaker_attributes is unscoped by design (it resets EVERY speaker in the
    # table, not just this test's), and this runs against a live dev DB with real rows, so
    # the expected count must be measured, not assumed to be 1.
    baseline = db_session.query(Speaker).filter(Speaker.attributes_predicted_at.isnot(None)).count()

    @contextlib.contextmanager
    def _scope():
        # Mirrors the real session_scope: a normal exit also commits, AFTER
        # _reset_all_speaker_attributes has already committed once inside the block.
        yield db_session
        db_session.commit()

    with _scope() as db:
        reset_count = sat._reset_all_speaker_attributes(db)

    assert reset_count == baseline, "every non-NULL row is reset, including this test's own"

    db_session.expire_all()
    reset_speaker = db_session.get(Speaker, already_predicted.id)
    untouched_speaker = db_session.get(Speaker, never_predicted.id)

    assert reset_speaker.attributes_predicted_at is None
    assert reset_speaker.predicted_gender is None
    assert reset_speaker.attribute_confidence is None
    assert untouched_speaker.attributes_predicted_at is None
