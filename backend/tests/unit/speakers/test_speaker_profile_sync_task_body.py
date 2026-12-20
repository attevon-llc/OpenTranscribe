"""The profile sync task: reports the service result, always closes its session, skips under a lock."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.services import opensearch_service
from app.tasks.speakers import speaker_profile_sync_task as mod
from app.utils import task_lock


@pytest.fixture
def env(monkeypatch):
    e = SimpleNamespace(session=SimpleNamespace(closed=False), result={"updated": 0}, boom=None)
    e.session.close = lambda: setattr(e.session, "closed", True)
    monkeypatch.setattr(mod, "SessionLocal", lambda: e.session)

    def sync(db):
        assert db is e.session
        if e.boom:
            raise e.boom
        return e.result

    monkeypatch.setattr(opensearch_service, "sync_speaker_profiles_to_opensearch", sync)

    @contextmanager
    def free(_key, timeout=0):
        yield True

    monkeypatch.setattr(task_lock.task_lock_manager, "acquire_lock", free)
    return e


def test_the_service_result_is_returned_and_logged_only_when_something_changed(env, caplog):
    env.result = {"updated": 3, "skipped": 1, "errors": 0}
    with caplog.at_level(logging.INFO):
        assert mod.speaker_profile_opensearch_sync_task.run() == env.result
    assert "Speaker profile sync" in caplog.text
    assert env.session.closed is True


def test_a_clean_pass_logs_nothing(env, caplog):
    env.result = {"updated": 0, "skipped": 9, "errors": 0}
    with caplog.at_level(logging.INFO):
        mod.speaker_profile_opensearch_sync_task.run()
    assert "Speaker profile sync" not in caplog.text


def test_the_session_is_closed_when_the_sync_raises(env):
    env.boom = RuntimeError("opensearch down")

    with pytest.raises(RuntimeError):
        mod.speaker_profile_opensearch_sync_task.run()

    assert env.session.closed is True


def test_a_held_lock_skips_without_opening_a_session(env, monkeypatch):
    @contextmanager
    def held(_key, timeout=0):
        yield False

    monkeypatch.setattr(task_lock.task_lock_manager, "acquire_lock", held)
    monkeypatch.setattr(mod, "SessionLocal", lambda: pytest.fail("no session while skipped"))

    result = mod.speaker_profile_opensearch_sync_task.run()

    assert result["skipped"] is True
