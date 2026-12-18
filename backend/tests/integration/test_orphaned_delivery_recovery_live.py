"""A worker SIGKILLed while holding a transcription stage: real Celery, real kombu, real Redis.

What this proves end to end, with a real ``celery worker`` subprocess whose whole process
group is SIGKILLed mid-stage (the shape of an OOM kill, a node loss, or a container killed at
the end of its stop grace period -- the prefork parent dies with its child, so
``reject_on_worker_lost`` never gets a chance):

1. The defect: kombu does NOT give the message back. It stays in the ``unacked`` hash (it
   would until the six-hour visibility timeout), and before this change
   ``celery_queue_reserved`` kept counting it as held work.
2. Once the run's lease lapses, the reserved gauge drops it and reports it as orphaned.
3. The reaper puts that exact stage back at the HEAD of its priority list -- ahead of a
   submission made after the kill -- removes it from ``unacked`` (so no six-hour duplicate),
   and a fresh worker runs it first, without the file ever leaving PROCESSING.

And, separately, what Celery's own soft shutdown does on this version (5.6.x) with a real
Redis broker, because the deployment advice depends on it.

Needs a Redis it may write to; uses database 15 and deletes only the keys it touched. Point
``REDIS_PORT`` (and ``REDIS_PASSWORD``) at it, e.g. a throwaway
``docker run -d -p 127.0.0.1:56380:6379 redis:7-alpine`` with ``REDIS_PORT=56380``. Postgres
is the usual test database (``db_session``).

Run:
    cd backend && REDIS_PORT=56380 pytest -m integration -o addopts="" \\
        tests/integration/test_orphaned_delivery_recovery_live.py -v
"""

from __future__ import annotations

import importlib
import json
import os
import signal
import subprocess  # starts a celery worker under test, fixed argv  # nosec B404
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from pathlib import Path

import pytest
import redis as redis_lib
from kombu import Connection
from kombu.transport.redis import Channel

from app.core.enums import FileStatus
from app.core.queues import CPUPriority
from app.models.media import MediaFile
from app.models.task import Task
from tests.fixtures.redis_accessors import route_redis_accessors
from tests.fixtures.stack_preflight import stack_port

pytestmark = [
    pytest.mark.integration,
    # One unacked hash per Redis DB: tests here must never run beside each other -- nor
    # beside test_celery_queue_depth_live.py, which uses the same db 15 and deletes that
    # same hash. Hence one group name shared by both modules.
    pytest.mark.xdist_group("redis_db15_live"),
]

BACKEND = Path(__file__).resolve().parents[2]
_TEST_DB = 15
_QUEUE = "cpu"
_PRIORITY = CPUPriority.PIPELINE_CRITICAL
_LEASE_TTL = 3
_STALE = 2


def _redis_url() -> str:
    password = os.environ.get("REDIS_PASSWORD", "")
    port = stack_port("REDIS_PORT")
    auth = f":{password}@" if password else ""
    return f"redis://{auth}127.0.0.1:{port}/{_TEST_DB}"


def _priority_key(priority: int) -> str:
    return _QUEUE if priority == 0 else f"{_QUEUE}{Channel.sep}{priority}"


def _delete_owned_keys(client: redis_lib.Redis) -> None:
    keys = [Channel.unacked_key, Channel.unacked_index_key, Channel.unacked_mutex_key]
    keys += [_priority_key(p) for p in range(10)]
    keys += list(client.scan_iter("orphan-test:*"))
    keys += list(client.scan_iter("transcription_*"))
    keys += list(client.scan_iter("_kombu.binding.*"))
    keys += list(client.scan_iter("celery-task-meta-*"))
    client.delete(*keys)


@pytest.fixture
def broker(monkeypatch):
    client = redis_lib.from_url(_redis_url())
    try:
        client.ping()
    except redis_lib.exceptions.RedisError as exc:
        pytest.skip(f"live Redis (db {_TEST_DB}) unreachable: {exc}")
    # Also at SETUP: a run killed before its teardown leaves an unacked hash and queue keys
    # behind in db 15. This used to SKIP on a non-empty unacked hash -- which made one
    # interrupted run disable the module on every later run. The only other writer of these
    # keys is test_celery_queue_depth_live.py, now serialised with this module by the shared
    # xdist_group, so anything found here is a leftover, not a concurrent run's state.
    _delete_owned_keys(client)
    monkeypatch.setenv("ORPHAN_TEST_BROKER_URL", _redis_url())
    # Every lease read/write in THIS process goes to the test Redis too -- through EVERY
    # accessor: the lease and replay reads use get_request_redis(), not get_redis().
    route_redis_accessors(monkeypatch, client)
    try:
        yield client
    finally:
        _delete_owned_keys(client)
        client.close()


@pytest.fixture
def worker_app(broker):
    module = importlib.import_module("tests.integration._orphan_worker_app")
    return importlib.reload(module)


@pytest.fixture
def workers():
    """Start real ``celery worker`` subprocesses; stop whatever is left at teardown."""
    started: list[subprocess.Popen] = []

    def _start(node: str | None = None, **extra_env: str) -> subprocess.Popen:
        env = {
            **os.environ,
            "ORPHAN_TEST_BROKER_URL": _redis_url(),
            "REDIS_URL": _redis_url(),
            "TRANSCRIPTION_HEARTBEAT_INTERVAL_SECONDS": "1",
            "TRANSCRIPTION_HEARTBEAT_TTL_SECONDS": str(_LEASE_TTL),
            "PYTHONPATH": str(BACKEND),
            **extra_env,
        }
        proc = subprocess.Popen(  # fixed argv, test-owned process  # nosec B603
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "tests.integration._orphan_worker_app",
                "worker",
                "-Q",
                _QUEUE,
                "-c",
                "1",
                "-P",
                "prefork",
                "--without-gossip",
                "--without-mingle",
                "-n",
                node or f"orphan-{uuid.uuid4().hex[:8]}@%h",
                "--loglevel",
                "INFO",
            ],
            cwd=BACKEND,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # its own process group: parent AND children die together
        )
        started.append(proc)
        return proc

    yield _start
    for proc in started:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)


@contextmanager
def _bridged_scope(db_session):
    yield db_session
    db_session.commit()


def _wait_for(predicate, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    pytest.fail(f"timed out after {timeout}s waiting for {what}")


def _run_row(db, user) -> tuple[MediaFile, Task]:
    media_file = MediaFile(
        uuid=str(uuid.uuid4()),
        user_id=user.id,
        filename="orphan-live.wav",
        storage_path=f"user_{user.id}/orphan-live-{uuid.uuid4().hex}.wav",
        file_size=1024,
        content_type="audio/wav",
        status=FileStatus.PROCESSING,
        retry_count=0,
    )
    db.add(media_file)
    db.commit()
    task = Task(
        id=f"orphan-live-{uuid.uuid4()}",
        user_id=user.id,
        media_file_id=media_file.id,
        task_type="transcription",
        status="in_progress",
        created_at=datetime.now(UTC),
    )
    db.add(task)
    db.commit()
    return media_file, task


def _send(broker, worker_app, media_file: MediaFile, task: Task, *, block: bool) -> None:
    """Publish one stage exactly as ``dispatch_transcription_pipeline`` does: mark the run
    queued first, then publish at the pipeline's priority."""
    from app.core.task_liveness import mark_queued

    if block:
        broker.set(worker_app.BLOCK_KEY.format(task_id=task.id), "1", ex=600)
    mark_queued(task.id)
    worker_app.app.send_task(
        "transcription.preprocess",
        kwargs={"file_uuid": str(media_file.uuid), "task_id": task.id},
        queue=_QUEUE,
        priority=_PRIORITY,
    )


def test_a_sigkilled_workers_stage_is_requeued_at_the_front_within_seconds(
    broker, worker_app, workers, db_session, normal_user, monkeypatch
):
    from app.core.celery_metrics import queue_snapshot
    from app.core.task_config import task_recovery_config
    from app.services.transcription.orphan_reaper import reclaim_orphaned_deliveries

    monkeypatch.setattr(task_recovery_config, "BROKER_ORPHAN_STALE", _STALE)
    monkeypatch.setattr(
        "app.services.transcription.transcription_retry.session_scope",
        lambda: _bridged_scope(db_session),
    )
    interrupted_file, interrupted = _run_row(db_session, normal_user)
    newer_file, newer = _run_row(db_session, normal_user)

    worker_a = workers()
    _send(broker, worker_app, interrupted_file, interrupted, block=True)
    _wait_for(
        lambda: interrupted.id.encode() in broker.lrange(worker_app.STARTED_KEY, 0, -1),
        60,
        "worker A to start the stage",
    )
    live = queue_snapshot(broker)[_QUEUE]
    assert live["reserved"] == 1, live  # a live, leased stage is held work

    # Kill the whole worker -- prefork parent included -- with no chance to clean up.
    os.killpg(worker_a.pid, signal.SIGKILL)
    worker_a.wait(timeout=10)
    # Within one lease TTL plus the stale grace, the dead stage stops counting as held work.
    dead = _wait_for(
        lambda: (lambda q: q if q["orphaned"] == 1 else None)(queue_snapshot(broker)[_QUEUE]),
        _LEASE_TTL + _STALE + 10,
        "the dead stage to read as orphaned",
    )

    # (1) The defect: kombu keeps the message, unacked, and will for the visibility timeout.
    assert broker.hlen(Channel.unacked_key) == 1
    # (2) ...but it is no longer counted as work a worker holds.
    assert dead["reserved"] == 0, dead
    assert dead["orphaned"] == 1, dead
    assert dead["oldest_unacked_age"] >= _LEASE_TTL

    # A file submitted after the kill, same priority, already waiting when the reaper runs.
    _send(broker, worker_app, newer_file, newer, block=False)

    with Connection(
        _redis_url(), transport_options=dict(worker_app.app.conf.broker_transport_options)
    ) as conn:
        summary = reclaim_orphaned_deliveries(connection=conn, held_ids=set())

    assert summary["requeued"] == 1, summary
    assert summary["lost_runs"] == 0, summary  # the newer file is queued, not lost
    # (3) Out of unacked -- it can never come back as a six-hour duplicate -- and at the head.
    assert broker.hlen(Channel.unacked_key) == 0
    waiting = broker.lrange(_priority_key(_PRIORITY), 0, -1)
    assert len(waiting) == 2
    assert interrupted.id.encode() in waiting[-1]  # BRPOP takes the right end first
    assert queue_snapshot(broker)[_QUEUE]["pending"] == 2

    # The interrupted file is still in flight -- never failed, never ERROR.
    db_session.expire_all()
    assert db_session.query(Task).filter(Task.id == interrupted.id).one().status == "in_progress"
    assert (
        db_session.query(MediaFile).filter(MediaFile.id == interrupted_file.id).one().status
        == FileStatus.PROCESSING
    )

    broker.delete(worker_app.BLOCK_KEY.format(task_id=interrupted.id))
    broker.rpush(worker_app.RELEASE_KEY.format(task_id=interrupted.id), "go")
    workers()
    done = _wait_for(
        lambda: (lambda d: d if len(d) >= 2 else None)(broker.lrange(worker_app.DONE_KEY, 0, -1)),
        60,
        "worker B to finish both stages",
    )
    assert [d.decode() for d in done] == [interrupted.id, newer.id]


def test_a_worker_restarted_in_place_does_not_shield_its_predecessors_stage(
    broker, worker_app, workers, db_session, normal_user, monkeypatch
):
    """Issue #1179: the dead worker comes back under the SAME node name (a container restarted
    in place keeps its hostname), and the reaper asks the REAL inspect broadcast who holds what.

    Every other test here passes ``held_ids=set()``; this one does not, because the question is
    exactly whether a live node with the dead one's name makes its predecessor's delivery look
    held. It does not: live workers report Celery message ids, and the restarted process never
    received this one.
    """
    from app.core.task_config import task_recovery_config
    from app.services.transcription.orphan_reaper import reclaim_orphaned_deliveries

    monkeypatch.setattr(task_recovery_config, "BROKER_ORPHAN_STALE", _STALE)
    monkeypatch.setattr(
        "app.services.transcription.transcription_retry.session_scope",
        lambda: _bridged_scope(db_session),
    )
    # The reaper's inspect broadcast goes to the test broker's workers.
    monkeypatch.setattr("app.core.celery.celery_app", worker_app.app)
    node = f"gpu-inplace-{uuid.uuid4().hex[:6]}@restarted-host"
    media_file, run = _run_row(db_session, normal_user)

    first = workers(node=node)
    _send(broker, worker_app, media_file, run, block=True)
    _wait_for(
        lambda: run.id.encode() in broker.lrange(worker_app.STARTED_KEY, 0, -1),
        60,
        "the first process to start the stage",
    )
    os.killpg(first.pid, signal.SIGKILL)
    first.wait(timeout=10)
    assert broker.hlen(Channel.unacked_key) == 1

    workers(node=node)  # restarted in place: same node name, new process
    _wait_for(
        lambda: worker_app.app.control.ping(destination=[node], timeout=1.0),
        60,
        "the restarted process to answer under the same node name",
    )
    from app.core.task_liveness import RunState
    from app.core.task_liveness import probe_runs

    _wait_for(
        lambda: probe_runs([run.id])[run.id].state == RunState.DEAD,
        _LEASE_TTL + 10,
        "the dead process's lease to lapse",
    )
    broker.delete(worker_app.BLOCK_KEY.format(task_id=run.id))
    with Connection(
        _redis_url(), transport_options=dict(worker_app.app.conf.broker_transport_options)
    ) as conn:
        # Real inspect broadcast (no held_ids); the clock is moved past the stale age instead
        # of sleeping through it.
        summary = reclaim_orphaned_deliveries(connection=conn, now=time.time() + _STALE + 1)

    assert summary.get("error") is None, summary
    assert summary["orphaned"] == 1, summary
    assert summary["requeued"] == 1, summary
    # ...and the restarted process, the only consumer, runs the predecessor's stage.
    done = _wait_for(
        lambda: broker.lrange(worker_app.DONE_KEY, 0, -1),
        60,
        "the restarted process to run the requeued stage",
    )
    assert [d.decode() for d in done] == [run.id]


def test_a_cold_shutdown_hands_a_running_stage_back_to_the_head_of_its_queue(
    broker, worker_app, workers, db_session, normal_user, monkeypatch
):
    """What Celery's soft/cold shutdown really does here (celery 5.6 + billiard 4.3.1+).

    A COLD shutdown (SIGQUIT; SIGTERM too under ``REMAP_SIGTERM=SIGQUIT``) waits
    ``worker_soft_shutdown_timeout``, then cancels the running ``acks_late`` task, and the
    cancel REJECTS with requeue: the message leaves ``unacked`` and is back on its priority
    list marked ``redelivered``. (billiard 4.3.0 let the cancel ACK it instead, dropping the
    message; that is the bug the 4.3.1 pin closes -- see
    ``tests/unit/tooling/test_billiard_shutdown_is_not_acked.py::
    test_the_shutdown_systemexit_is_reported_as_a_lost_worker_not_a_result``.) A WARM
    shutdown, plain SIGTERM, never applies the soft timeout; it waits for running tasks with
    no limit.

    The run must not read "queued" on the way out (lease released), the reaper must NOT treat
    it as lost -- it is first in line, and re-dispatching it would run it twice -- and a fresh
    worker must run the restored stage exactly once.
    """
    from app.core.task_config import task_recovery_config
    from app.core.task_liveness import RunState
    from app.core.task_liveness import probe_runs
    from app.services.jobs.task_recovery_service import TaskRecoveryService
    from app.services.transcription.orphan_reaper import reclaim_orphaned_deliveries

    monkeypatch.setattr(task_recovery_config, "BROKER_ORPHAN_STALE", 0)
    # The run row is seconds old; the reclaim grace (issue #1178) is compressed like the stale age.
    monkeypatch.setattr(task_recovery_config, "TRANSCRIPTION_RECLAIM_GRACE", 0)
    monkeypatch.setattr(
        "app.services.transcription.transcription_retry.session_scope",
        lambda: _bridged_scope(db_session),
    )
    redispatched: list[int] = []

    def _record_retry(_self, file_id, countdown=None):
        redispatched.append(file_id)
        return True

    monkeypatch.setattr(TaskRecoveryService, "schedule_file_retry", _record_retry)
    monkeypatch.setattr(
        "app.services.notifications.transcription_notifications.send_progress_notification",
        lambda *_a, **_kw: None,
    )
    media_file, run = _run_row(db_session, normal_user)
    worker = workers(ORPHAN_TEST_SOFT_SHUTDOWN="1")
    _send(broker, worker_app, media_file, run, block=True)
    _wait_for(
        lambda: run.id.encode() in broker.lrange(worker_app.STARTED_KEY, 0, -1),
        60,
        "the worker to start the stage",
    )

    os.kill(worker.pid, signal.SIGQUIT)
    worker.wait(timeout=60)

    # The message is back at the head of its queue, flagged redelivered, and not unacked.
    assert broker.hlen(Channel.unacked_key) == 0
    waiting = broker.lrange(_priority_key(_PRIORITY), 0, -1)
    assert len(waiting) == 1 and run.id.encode() in waiting[0], waiting
    assert json.loads(waiting[0])["properties"]["delivery_info"]["redelivered"] is True, waiting
    assert broker.lrange(worker_app.DONE_KEY, 0, -1) == []
    # ...and the run does not pretend to hold a lease.
    assert probe_runs([run.id])[run.id].state == RunState.DEAD

    with Connection(
        _redis_url(), transport_options=dict(worker_app.app.conf.broker_transport_options)
    ) as conn:
        summary = reclaim_orphaned_deliveries(connection=conn, held_ids=set())

    # First in line is not lost: no second copy is dispatched and the attempt is not failed.
    assert summary["lost_runs"] == 0, summary
    assert redispatched == []
    db_session.expire_all()
    assert db_session.query(Task).filter(Task.id == run.id).one().status == "in_progress"
    assert (
        db_session.query(MediaFile).filter(MediaFile.id == media_file.id).one().status
        == FileStatus.PROCESSING
    )

    # A fresh worker runs the restored stage, once.
    broker.delete(worker_app.BLOCK_KEY.format(task_id=run.id))
    workers()
    done = _wait_for(
        lambda: broker.lrange(worker_app.DONE_KEY, 0, -1),
        60,
        "the fresh worker to run the restored stage",
    )
    assert [d.decode() for d in done] == [run.id]


def _fetch_one(conn: Connection):
    """Take one message off the queue the way a worker does, leaving it unacked."""
    from kombu import Queue

    received = []
    with conn.Consumer(Queue(_QUEUE), callbacks=[lambda _body, msg: received.append(msg)]) as _c:
        conn.drain_events(timeout=5)
    return received[0]


def test_a_stage_that_stands_down_is_requeued_at_the_head_not_the_back(broker, worker_app):
    """Graceful stand-down (shutdown abort, broken CUDA context) must keep the file's place.

    kombu answers ``Reject(requeue=True)`` with an LPUSH -- the BACK of the queue, behind
    everything submitted while the stage ran. ``requeue_own_delivery_to_front`` moves the
    message to the head with kombu's own ``restore_by_tag`` instead.
    """
    from app.core.broker_orphans import requeue_own_delivery_to_front

    transport = dict(worker_app.app.conf.broker_transport_options)
    with Connection(_redis_url(), transport_options=transport) as conn:
        interrupted = worker_app.app.send_task(
            "transcription.preprocess",
            kwargs={"file_uuid": "f-old", "task_id": "run-old"},
            queue=_QUEUE,
            priority=_PRIORITY,
        )
        message = _fetch_one(conn)  # a worker picked up the older file...
        assert broker.hlen(Channel.unacked_key) == 1
        newer = worker_app.app.send_task(  # ...and a newer one arrived while it ran
            "transcription.preprocess",
            kwargs={"file_uuid": "f-new", "task_id": "run-new"},
            queue=_QUEUE,
            priority=_PRIORITY,
        )

        assert requeue_own_delivery_to_front(interrupted.id, connection=conn) is True
        message.reject(requeue=False)  # what the stage's Reject(requeue=False) does

        assert broker.hlen(Channel.unacked_key) == 0
        waiting = broker.lrange(_priority_key(_PRIORITY), 0, -1)
        assert interrupted.id.encode() in waiting[-1]  # next out (BRPOP takes the right end)
        assert newer.id.encode() in waiting[0]
        assert broker.exists("transcription_queued:run-old")


def test_kombu_reject_with_requeue_alone_sends_the_stage_to_the_back(broker, worker_app):
    """CONTROL for the test above: the plain requeue really does lose the file's place."""
    transport = dict(worker_app.app.conf.broker_transport_options)
    with Connection(_redis_url(), transport_options=transport) as conn:
        interrupted = worker_app.app.send_task(
            "transcription.preprocess",
            kwargs={"file_uuid": "f-old", "task_id": "run-old"},
            queue=_QUEUE,
            priority=_PRIORITY,
        )
        message = _fetch_one(conn)
        newer = worker_app.app.send_task(
            "transcription.preprocess",
            kwargs={"file_uuid": "f-new", "task_id": "run-new"},
            queue=_QUEUE,
            priority=_PRIORITY,
        )

        message.reject(requeue=True)

        waiting = broker.lrange(_priority_key(_PRIORITY), 0, -1)
        assert newer.id.encode() in waiting[-1]
        assert interrupted.id.encode() in waiting[0]


# --- deliveries a dead worker held that must NOT be re-run, and ones the reaper used to ignore --


def _cancel(db, media_file: MediaFile, task: Task) -> None:
    """What ``cancel_active_task`` does: arm the flag, mark the file CANCELLING, keep the run."""
    from app.core.task_cancellation import request_cancel

    assert request_cancel(task.id, str(media_file.uuid))
    media_file.cancellation_requested = True
    media_file.status = FileStatus.CANCELLING
    db.commit()


def test_a_dead_workers_stage_for_a_file_being_cancelled_is_discarded_not_requeued(
    broker, worker_app, workers, db_session, normal_user, monkeypatch
):
    """The user cancelled the file, then the worker holding its stage died.

    The run's Task row is still ``in_progress`` (only a worker's confirmation or
    ``reconcile_cancellation`` ends it), so the reaper used to read it as a current run: it
    spent one of the file's infrastructure requeues and put the stage back at the HEAD of the
    queue, ahead of every live submission -- re-running work the user asked to stop.
    """
    from app.core.redis import get_request_redis
    from app.core.task_config import task_recovery_config
    from app.core.task_liveness import INFRA_REQUEUES_KEY
    from app.services.transcription.orphan_reaper import reclaim_orphaned_deliveries

    monkeypatch.setattr(task_recovery_config, "BROKER_ORPHAN_STALE", _STALE)
    monkeypatch.setattr(
        "app.services.transcription.transcription_retry.session_scope",
        lambda: _bridged_scope(db_session),
    )
    media_file, run = _run_row(db_session, normal_user)
    worker = workers()
    _send(broker, worker_app, media_file, run, block=True)
    _wait_for(
        lambda: run.id.encode() in broker.lrange(worker_app.STARTED_KEY, 0, -1),
        60,
        "the worker to start the stage",
    )
    _cancel(db_session, media_file, run)

    os.killpg(worker.pid, signal.SIGKILL)
    worker.wait(timeout=10)
    _wait_for(
        lambda: _probe_dead(run.id), _LEASE_TTL + _STALE + 10, "the dead stage's lease to lapse"
    )

    with Connection(
        _redis_url(), transport_options=dict(worker_app.app.conf.broker_transport_options)
    ) as conn:
        summary = reclaim_orphaned_deliveries(
            connection=conn, held_ids=set(), now=time.time() + _STALE + 1
        )

    assert summary["orphaned"] == 1, summary
    assert summary["requeued"] == 0, summary
    assert summary["discarded"] == 1, summary
    assert broker.hlen(Channel.unacked_key) == 0  # gone from unacked: no 6 h redelivery either
    assert broker.llen(_priority_key(_PRIORITY)) == 0  # and NOT back on the queue
    assert (
        int(get_request_redis().zscore(INFRA_REQUEUES_KEY, str(media_file.uuid)) or 0) == 0
    )  # no infrastructure budget spent
    db_session.expire_all()
    # The cancellation is left to its own backstop (reconcile_cancellation), untouched here.
    assert db_session.query(Task).filter(Task.id == run.id).one().status == "in_progress"
    assert (
        db_session.query(MediaFile).filter(MediaFile.id == media_file.id).one().status
        == FileStatus.CANCELLING
    )


def _probe_dead(run_id: str) -> bool:
    from app.core.task_liveness import RunState
    from app.core.task_liveness import probe_runs

    return probe_runs([run_id])[run_id].state == RunState.DEAD


def test_a_lost_run_of_a_file_being_cancelled_is_not_redispatched(
    broker, db_session, normal_user, monkeypatch
):
    """Worker AND message gone (a cold shutdown acks the running stage) after a cancel.

    The lost-run half re-dispatched every in-flight run with no lease and nothing queued --
    including one the user had cancelled, which put the file back to PENDING under a brand-new
    run that carries no cancellation flag: the cancelled file was transcribed after all.
    """
    from app.core.task_config import task_recovery_config
    from app.services.jobs.task_recovery_service import TaskRecoveryService
    from app.services.transcription.orphan_reaper import reclaim_orphaned_deliveries

    monkeypatch.setattr(task_recovery_config, "BROKER_ORPHAN_STALE", 0)
    monkeypatch.setattr(
        "app.services.transcription.transcription_retry.session_scope",
        lambda: _bridged_scope(db_session),
    )
    redispatched: list[int] = []

    def _record_retry(_self, file_id, countdown=None):
        redispatched.append(file_id)
        return True

    monkeypatch.setattr(TaskRecoveryService, "schedule_file_retry", _record_retry)
    media_file, run = _run_row(db_session, normal_user)
    _cancel(db_session, media_file, run)
    assert _probe_dead(run.id)  # no lease, nothing queued: the run reads as lost

    with Connection(_redis_url()) as conn:
        summary = reclaim_orphaned_deliveries(connection=conn, held_ids=set())

    assert summary["lost_runs"] == 0, summary
    assert redispatched == []
    db_session.expire_all()
    assert db_session.query(Task).filter(Task.id == run.id).one().status == "in_progress"
    assert (
        db_session.query(MediaFile).filter(MediaFile.id == media_file.id).one().status
        == FileStatus.CANCELLING
    )


def _send_untracked(broker, worker_app, job_id: str, *, block: bool, countdown: float = 0):
    if block:
        broker.set(worker_app.BLOCK_KEY.format(task_id=job_id), "1", ex=600)
    return worker_app.app.send_task(
        "orphan_test.untracked",
        args=[job_id],
        queue=_QUEUE,
        priority=_PRIORITY,
        countdown=countdown or None,
    )


def test_a_dead_workers_untracked_task_is_requeued_at_the_front(
    broker, worker_app, workers, db_session, monkeypatch
):
    """An ``acks_late`` task that is not a transcription stage, held by a SIGKILLed worker.

    It has no run lease, so the reaper never looked at it: it sat in ``unacked`` -- counted as
    reserved work -- for the whole six-hour visibility timeout. With no live worker holding it
    it is put back at the head of its queue like a stage, and a fresh worker runs it first.
    """
    from app.core.broker_orphans import read_unacked
    from app.core.task_config import task_recovery_config
    from app.services.transcription.orphan_reaper import reclaim_orphaned_deliveries

    monkeypatch.setattr(task_recovery_config, "BROKER_ORPHAN_UNTRACKED_STALE", _STALE)
    worker_a = workers()
    _send_untracked(broker, worker_app, "job-interrupted", block=True)
    _wait_for(
        lambda: b"job-interrupted" in broker.lrange(worker_app.STARTED_KEY, 0, -1),
        60,
        "worker A to start the task",
    )
    os.killpg(worker_a.pid, signal.SIGKILL)
    worker_a.wait(timeout=10)
    assert broker.hlen(Channel.unacked_key) == 1
    _send_untracked(broker, worker_app, "job-newer", block=False)
    transport = dict(worker_app.app.conf.broker_transport_options)

    # Still within the grace period: nothing is concluded yet.
    with Connection(_redis_url(), transport_options=transport) as conn:
        early = reclaim_orphaned_deliveries(connection=conn, held_ids=set(), now=time.time() - 60)
    assert early["requeued"] == 0, early
    # A live worker reporting it as held keeps it, however old.
    (held_id,) = [d.stage_id for d in read_unacked(broker)]
    assert held_id is not None
    with Connection(_redis_url(), transport_options=transport) as conn:
        held = reclaim_orphaned_deliveries(
            connection=conn, held_ids={held_id}, now=time.time() + 3600
        )
    assert held["requeued"] == 0, held
    assert broker.hlen(Channel.unacked_key) == 1

    with Connection(_redis_url(), transport_options=transport) as conn:
        summary = reclaim_orphaned_deliveries(
            connection=conn, held_ids=set(), now=time.time() + _STALE + 1
        )

    assert summary["orphaned"] == 1, summary
    assert summary["requeued"] == 1, summary
    assert broker.hlen(Channel.unacked_key) == 0
    waiting = broker.lrange(_priority_key(_PRIORITY), 0, -1)
    assert len(waiting) == 2
    assert b"job-interrupted" in waiting[-1]  # next out: BRPOP takes the right end first

    broker.delete(worker_app.BLOCK_KEY.format(task_id="job-interrupted"))
    broker.rpush(worker_app.RELEASE_KEY.format(task_id="job-interrupted"), "go")
    workers()
    done = _wait_for(
        lambda: (lambda d: d if len(d) >= 2 else None)(broker.lrange(worker_app.DONE_KEY, 0, -1)),
        60,
        "worker B to run both tasks",
    )
    assert [d.decode() for d in done] == ["job-interrupted", "job-newer"]


def test_a_dead_workers_eta_task_is_requeued_only_after_its_eta(
    broker, worker_app, workers, monkeypatch
):
    """A countdown task (a retry, a scheduled backstop) waits in the WORKER's memory.

    The worker took it off the queue at once, so it sits in ``unacked`` while its ETA runs
    down; when that worker dies, the task is lost with it until the visibility timeout. It is
    restored once its ETA has passed -- never before, which would only make a live worker
    hold it again.
    """
    from app.core.task_config import task_recovery_config
    from app.services.transcription.orphan_reaper import reclaim_orphaned_deliveries

    monkeypatch.setattr(task_recovery_config, "BROKER_ORPHAN_UNTRACKED_STALE", _STALE)
    worker = workers()
    _send_untracked(broker, worker_app, "job-scheduled", block=False, countdown=30)
    _wait_for(lambda: broker.hlen(Channel.unacked_key) == 1, 60, "the worker to take the ETA task")
    os.killpg(worker.pid, signal.SIGKILL)
    worker.wait(timeout=10)
    transport = dict(worker_app.app.conf.broker_transport_options)

    with Connection(_redis_url(), transport_options=transport) as conn:
        before_eta = reclaim_orphaned_deliveries(
            connection=conn, held_ids=set(), now=time.time() + 10
        )
    assert before_eta["requeued"] == 0, before_eta
    assert broker.hlen(Channel.unacked_key) == 1

    with Connection(_redis_url(), transport_options=transport) as conn:
        after_eta = reclaim_orphaned_deliveries(
            connection=conn, held_ids=set(), now=time.time() + 30 + _STALE + 1
        )
    assert after_eta["requeued"] == 1, after_eta
    assert broker.hlen(Channel.unacked_key) == 0
    assert broker.llen(_priority_key(_PRIORITY)) == 1


@pytest.mark.parametrize(
    ("state", "outcome", "left_in_unacked", "on_queue"),
    [
        # Heartbeating under task_replay: a live worker runs it although inspect missed it.
        ("heartbeat", None, 1, 0),
        # Recorded by task_replay, heartbeat lapsed: that sweep re-sends it under the same id,
        # so this copy is dropped rather than restored (restoring it too runs it twice).
        ("replay_record", "discarded", 0, 0),
        # Put back BROKER_ORPHAN_MAX_REQUEUES times already: it kills its workers; stop.
        ("exhausted", "exhausted", 0, 0),
        # None of the above: restored to its queue.
        ("plain", "requeued", 0, 1),
    ],
)
def test_an_untracked_orphan_defers_to_task_replay_and_stops_at_its_cap(
    broker, worker_app, monkeypatch, state, outcome, left_in_unacked, on_queue
):
    from app.core import task_replay
    from app.core.task_config import task_recovery_config
    from app.services.transcription.orphan_reaper import UNTRACKED_REQUEUES_KEY
    from app.services.transcription.orphan_reaper import reclaim_orphaned_deliveries

    monkeypatch.setattr(task_recovery_config, "BROKER_ORPHAN_UNTRACKED_STALE", _STALE)
    transport = dict(worker_app.app.conf.broker_transport_options)
    with Connection(_redis_url(), transport_options=transport) as conn:
        sent = _send_untracked(broker, worker_app, "job-x", block=False)
        _fetch_one(conn)  # a worker took it and then vanished
        assert broker.hlen(Channel.unacked_key) == 1
        if state == "heartbeat":
            broker.set(task_replay.HEARTBEAT_KEY.format(task_id=sent.id), "1", ex=60)
        elif state == "replay_record":
            broker.hset(task_replay.REPLAY_HASH, sent.id, "{}")
        elif state == "exhausted":
            broker.set(
                UNTRACKED_REQUEUES_KEY.format(task_id=sent.id),
                task_recovery_config.BROKER_ORPHAN_MAX_REQUEUES,
            )

        summary = reclaim_orphaned_deliveries(
            connection=conn, held_ids=set(), now=time.time() + _STALE + 1
        )

        if outcome is None:
            assert summary["orphaned"] == 0, summary
        else:
            assert summary["orphaned"] == 1, summary
            assert summary[outcome] == 1, summary
        assert broker.hlen(Channel.unacked_key) == left_in_unacked
        assert broker.llen(_priority_key(_PRIORITY)) == on_queue
    broker.delete(
        task_replay.REPLAY_HASH,
        task_replay.HEARTBEAT_KEY.format(task_id=sent.id),
        UNTRACKED_REQUEUES_KEY.format(task_id=sent.id),
    )
