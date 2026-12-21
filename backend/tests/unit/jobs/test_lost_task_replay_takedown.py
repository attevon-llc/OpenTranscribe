"""The lost-task replay never sends a quarantined file's transcript to an LLM task (D-046, S4).

``ai.generate_summary``, ``ai.extract_topics`` and ``ai.identify_speakers`` are replayable: a
worker that died mid-run has its run re-sent. For a file under takedown that re-send is an LLM
call over a taken-down transcript, possibly to a remote provider. Those replays are dropped and
their rows failed; the post-transcription sweep produces the missing results after release. Every
other replay of the same file still goes out: the access-index and availability rewrites are how
the takedown reaches search. Real rows; the replay store is the dict-backed Redis stand-in.
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.core import task_replay as tr
from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.task import Task
from app.services.jobs import lost_task_reclaim as reclaim
from tests.unit.support._fake_liveness_redis import FakeRedis
from tests.unit.support._fake_liveness_redis import install_fake_redis

pytestmark = pytest.mark.unit


@contextmanager
def _bridged(db_session):
    yield db_session
    db_session.commit()


@pytest.fixture
def fake_redis(monkeypatch, db_session) -> FakeRedis:
    fake = install_fake_redis(monkeypatch)
    monkeypatch.setattr(tr, "_ensure_beat_thread", lambda: None)
    monkeypatch.setattr(tr, "_running", set())
    monkeypatch.setattr("app.db.session_utils.session_scope", lambda: _bridged(db_session))
    monkeypatch.setattr(reclaim, "session_scope", lambda: _bridged(db_session))
    return fake


class _FakeTask:
    priority = None

    def __init__(self, name: str) -> None:
        self.name = name
        self.request = SimpleNamespace(
            delivery_info={"routing_key": "nlp", "priority": 4}, is_eager=False
        )


class _Sent:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, name, **options):
        self.calls.append((name, options))


def _file(db, owner, *, quarantined: bool) -> MediaFile:
    row = MediaFile(
        uuid=uuid.uuid4(),
        user_id=owner.id,
        filename="r.wav",
        storage_path=f"u/{uuid.uuid4().hex}.wav",
        file_size=1,
        content_type="audio/wav",
        status=FileStatus.QUARANTINED if quarantined else FileStatus.COMPLETED,
        is_quarantined=quarantined,
    )
    db.add(row)
    db.commit()
    return row


def _dead_run(db, fake: FakeRedis, owner, media_file, name: str, kwargs: dict) -> str:
    task_id = f"replay-{uuid.uuid4()}"
    long_ago = datetime.now(UTC) - timedelta(hours=2)
    db.add(
        Task(
            id=task_id,
            user_id=owner.id,
            media_file_id=media_file.id,
            task_type=name,
            status="in_progress",
            created_at=long_ago,
            updated_at=long_ago,
        )
    )
    db.commit()
    tr.on_task_start(_FakeTask(name), task_id, [], kwargs)
    fake.lapse(tr.HEARTBEAT_KEY.format(task_id=task_id))
    record = json.loads(fake.hget(tr.REPLAY_HASH, task_id) or "{}")
    record["recorded_at"] = time.time() - 600
    fake.hset(tr.REPLAY_HASH, task_id, json.dumps(record))
    return task_id


def test_an_llm_replay_of_a_quarantined_file_is_dropped_and_others_still_go(
    fake_redis, db_session, normal_user
):
    held = _file(db_session, normal_user, quarantined=True)
    free = _file(db_session, normal_user, quarantined=False)
    held_summary = _dead_run(
        db_session,
        fake_redis,
        normal_user,
        held,
        "ai.generate_summary",
        {"file_uuid": str(held.uuid)},
    )
    held_index = _dead_run(
        db_session,
        fake_redis,
        normal_user,
        held,
        "update_file_access_index",
        {"file_uuid": str(held.uuid)},
    )
    free_topics = _dead_run(
        db_session,
        fake_redis,
        normal_user,
        free,
        "ai.extract_topics",
        {"file_uuid": str(free.uuid)},
    )
    sent = _Sent()

    reclaim.reclaim_lost_tasks(send_task=sent)

    sent_ids = {options["task_id"] for _name, options in sent.calls}
    assert held_summary not in sent_ids
    assert {held_index, free_topics} <= sent_ids
    assert fake_redis.hget(tr.REPLAY_HASH, held_summary) is None
    db_session.expire_all()
    assert db_session.get(Task, held_summary).status == "failed"
