"""The latest progress frame of a processing file lives in Redis and reaches the responses."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.enums import TranscriptionStage
from app.models.media import FileStatus
from app.services.files import file_progress
from app.services.notifications import transcription_notifications as notifications

pytestmark = pytest.mark.unit


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.mget_calls: list[list[str]] = []
        self.get_calls = 0

    def set(self, key, value, ex=None):
        self.store[key] = value
        self.ttls[key] = ex
        return True

    def mget(self, keys):
        self.mget_calls.append(list(keys))
        return [self.store.get(k) for k in keys]

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)
        return len(keys)

    def get(self, key):
        self.get_calls += 1
        return self.store.get(key)


class _Down:
    def set(self, *a, **k):
        raise RedisConnectionError("down")

    def mget(self, *a, **k):
        raise RedisConnectionError("down")

    def delete(self, *a, **k):
        raise RedisConnectionError("down")


@pytest.fixture
def fake(monkeypatch):
    client = _FakeRedis()
    monkeypatch.setattr(file_progress, "get_request_redis", lambda: client)
    return client


def _resp():
    return SimpleNamespace(progress=None, progress_step=None)


def _file(file_id, status=FileStatus.PROCESSING):
    return SimpleNamespace(id=file_id, status=status)


def test_store_writes_one_key_with_a_ttl(fake):
    file_progress.store_frame(7, 31, "Running AI transcription", "transcribe")
    assert list(fake.store) == ["file_progress:7"]
    assert fake.ttls["file_progress:7"] == file_progress.TTL_SECONDS
    frame = json.loads(fake.store["file_progress:7"])
    assert (frame["percentage"], frame["step"], frame["stage"]) == (
        31,
        "Running AI transcription",
        "transcribe",
    )


def test_progress_notification_stores_the_frame(fake, monkeypatch):
    monkeypatch.setattr(notifications, "send_notification_with_retry", lambda *a, **k: True)
    notifications.send_progress_notification(
        1, 7, 0.4, "Analyzing speaker patterns", TranscriptionStage.DIARIZE
    )
    assert json.loads(fake.store["file_progress:7"])["percentage"] == 40


def test_response_gets_the_stored_frame(fake):
    file_progress.store_frame(7, 31, "step", None)
    resp = _resp()
    file_progress.attach_live_progress([(_file(7), resp)])
    assert (resp.progress, resp.progress_step) == (31, "step")


def test_a_page_is_one_mget_and_only_processing_files_are_read(fake):
    for i in (1, 2, 3):
        file_progress.store_frame(i, i * 10, "s", None)
    files = [_file(1), _file(2), _file(3, FileStatus.COMPLETED), _file(4)]
    resps = [_resp() for _ in files]
    file_progress.attach_live_progress(zip(files, resps, strict=True))
    assert fake.mget_calls == [["file_progress:1", "file_progress:2", "file_progress:4"]]
    assert fake.get_calls == 0
    assert [r.progress for r in resps] == [10, 20, None, None]


def test_no_lookup_when_nothing_is_processing(fake):
    file_progress.attach_live_progress([(_file(1, FileStatus.COMPLETED), _resp())])
    assert fake.mget_calls == []


def test_a_stale_frame_is_ignored(fake):
    fake.store["file_progress:7"] = json.dumps(
        {
            "percentage": 50,
            "step": "x",
            "stage": None,
            "updated_at": time.time() - file_progress.MAX_AGE_SECONDS - 5,
        }
    )
    resp = _resp()
    file_progress.attach_live_progress([(_file(7), resp)])
    assert resp.progress is None


def test_a_corrupt_frame_is_ignored(fake):
    fake.store["file_progress:7"] = "not json"
    resp = _resp()
    file_progress.attach_live_progress([(_file(7), resp)])
    assert resp.progress is None


def test_redis_error_never_fails_a_write_or_a_read(monkeypatch):
    monkeypatch.setattr(file_progress, "get_request_redis", lambda: _Down())
    file_progress.store_frame(7, 10, "s", None)
    resp = _resp()
    file_progress.attach_live_progress([(_file(7), resp)])
    assert resp.progress is None


def test_redis_error_does_not_fail_the_job_notification(monkeypatch):
    monkeypatch.setattr(file_progress, "get_request_redis", lambda: _Down())
    sent: list[tuple] = []

    def _send(*args, **kwargs) -> bool:
        sent.append(args)
        return True

    monkeypatch.setattr(notifications, "send_notification_with_retry", _send)
    notifications.send_progress_notification(1, 7, 0.4, "m", TranscriptionStage.DIARIZE)
    assert len(sent) == 1


def test_completion_clears_the_frame_so_a_reprocess_does_not_show_the_old_percentage(
    fake, monkeypatch
):
    from app.services.files import file_availability

    monkeypatch.setattr(notifications, "send_notification_with_retry", lambda *a, **k: True)
    monkeypatch.setattr(file_availability, "is_notification_suppressed", lambda *a: True)
    file_progress.store_frame(7, 95, "Finalizing", None)
    assert 7 in file_progress.load_frames([7])
    notifications.send_completion_notification(1, 7)
    assert file_progress.load_frames([7]) == {}
    resp = _resp()
    file_progress.attach_live_progress([(_file(7), resp)])  # reprocessed: PROCESSING again
    assert resp.progress is None


def test_an_error_clears_the_frame(fake, monkeypatch):
    monkeypatch.setattr(notifications, "send_notification_with_retry", lambda *a, **k: True)
    file_progress.store_frame(7, 40, "Transcribing", None)
    notifications.send_error_notification(1, 7, "boom")
    assert file_progress.load_frames([7]) == {}


def test_a_redis_error_does_not_fail_the_completion_notification(monkeypatch):
    from app.services.files import file_availability

    monkeypatch.setattr(file_progress, "get_request_redis", lambda: _Down())
    sent: list[tuple] = []

    def _send(*args, **kwargs) -> bool:
        sent.append(args)
        return True

    monkeypatch.setattr(notifications, "send_notification_with_retry", _send)
    monkeypatch.setattr(file_availability, "is_notification_suppressed", lambda *a: True)
    notifications.send_completion_notification(1, 7)
    assert len(sent) == 1
