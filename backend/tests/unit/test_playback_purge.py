"""The engine's playback cache is purged when a file's media must stop being reachable.

DEFECT THIS CATCHES: the engine keeps a spooled copy of the original and the transcoded segments of
every file that was played. A deleted, erased, taken-down or re-tracked file whose cache survived
would keep its bytes on a volume the storage-side purge never touches. Request paths are closed by
the per-request availability check; these tests pin that the bytes go too, and that the purge task
retries with Celery's own backoff and gives up loudly.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from kombu.exceptions import OperationalError

from app.core.celery_routing import TASK_ROUTES
from app.engine_client import playback as engine_playback
from app.services.files import file_cleanup_service as cleanup
from app.services.playback import purge_service
from app.tasks.playback import playback_purge

pytestmark = pytest.mark.unit

FILE_UUID = "5b1b7b1e-9f0e-4f6c-8a0f-0d2b2f0f1c11"


@pytest.fixture
def queued(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(
        purge_service.celery_app,
        "send_task",
        lambda name, args, **_k: calls.append(args[0]) if name == purge_service.TASK_NAME else None,
    )
    return calls


def _engine(monkeypatch, handler: Callable[[httpx.Request], httpx.Response]) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(
        engine_playback,
        "_control_client",
        lambda: httpx.Client(transport=httpx.MockTransport(_handle)),
    )
    return seen


# --------------------------------------------------------------------------- the engine call


@pytest.mark.parametrize("code", [200, 204, 404])
def test_the_engine_purge_accepts_done_and_already_absent(monkeypatch, code):
    seen = _engine(monkeypatch, lambda _r: httpx.Response(code))

    engine_playback.purge_file(FILE_UUID)

    assert seen[0].method == "DELETE"
    assert seen[0].url.path == f"/v1/playback/files/{FILE_UUID}"


@pytest.mark.parametrize("code", [500, 503, 401])
def test_an_engine_that_does_not_confirm_is_an_error_the_task_retries(monkeypatch, code):
    _engine(monkeypatch, lambda _r: httpx.Response(code))

    with pytest.raises(engine_playback.PlaybackUnavailableError):
        engine_playback.purge_file(FILE_UUID)


def test_an_unreachable_engine_is_an_error_the_task_retries(monkeypatch):
    def _refuse(request):
        raise httpx.ConnectError("refused", request=request)

    _engine(monkeypatch, _refuse)

    with pytest.raises(engine_playback.PlaybackUnavailableError):
        engine_playback.purge_file(FILE_UUID)


# --------------------------------------------------------------------------- the task


def test_the_task_purges_through_the_engine_and_is_idempotent(monkeypatch):
    monkeypatch.setattr(playback_purge, "engine_registered", lambda: True)
    seen = _engine(monkeypatch, lambda _r: httpx.Response(204))

    first = playback_purge.purge_playback_cache_task.run(FILE_UUID)
    second = playback_purge.purge_playback_cache_task.run(FILE_UUID)

    assert first == second == {"status": "purged"}
    assert len(seen) == 2


def test_a_deployment_without_an_engine_has_nothing_to_purge(monkeypatch):
    monkeypatch.setattr(playback_purge, "engine_registered", lambda: False)

    assert playback_purge.purge_playback_cache_task.run(FILE_UUID) == {"status": "no_engine"}


def test_the_task_retries_with_celery_backoff_and_runs_on_the_cpu_queue():
    task = playback_purge.purge_playback_cache_task

    assert engine_playback.PlaybackUnavailableError in task.autoretry_for
    assert task.max_retries == 10
    assert task.retry_backoff == 5
    assert task.retry_backoff_max == 300
    assert task.retry_jitter is True
    assert task.acks_late is True
    assert TASK_ROUTES["media.purge_playback_cache"]["queue"] == "cpu"


# --------------------------------------------------------------------------- queueing


def test_queue_purge_dispatches_the_task_without_waiting_on_the_broker(monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(purge_service.celery_app, "send_task", lambda *a, **k: seen.append((a, k)))

    purge_service.queue_purge(FILE_UUID)

    assert seen == [(("media.purge_playback_cache",), {"args": [FILE_UUID], "retry": False})]


def test_a_broker_outage_never_fails_the_delete_but_is_logged_as_an_error(monkeypatch, caplog):
    def _down(*_a, **_k):
        raise OperationalError("broker down")

    monkeypatch.setattr(purge_service.celery_app, "send_task", _down)

    purge_service.queue_purge(FILE_UUID)

    assert any(r.levelname == "ERROR" and FILE_UUID in r.getMessage() for r in caplog.records), (
        caplog.text
    )


# --------------------------------------------------------------------------- call sites


def test_a_file_purge_queues_the_cache_purge(queued, monkeypatch):
    monkeypatch.setattr(cleanup, "delete_file_storage_artifacts", lambda *_a, **_k: True)
    monkeypatch.setattr(cleanup, "_cleanup_opensearch_for_file", lambda *_a, **_k: [])
    monkeypatch.setattr(cleanup, "forget_engine_state", lambda _u: [])
    monkeypatch.setattr(cleanup, "_clear_reindex_coordination_keys", lambda _u: None)
    plan = {
        "file_uuid": FILE_UUID,
        "file_id": 1,
        "filename": "a.avi",
        "storage_path": "k",
        "thumbnail_path": None,
    }

    assert cleanup._purge_external_copies(plan) == []

    assert queued == [FILE_UUID]


def test_a_takedown_queues_the_cache_purge(admin_user, db_session, queued, monkeypatch):
    import app.services.storage.object_controls as object_controls_minio_service
    from app.models.media import MediaFile
    from app.services.takedown.takedown_service import TakedownActor
    from app.services.takedown.takedown_service import quarantine_file

    monkeypatch.setattr(
        object_controls_minio_service,
        "write_object_quarantine_tag",
        lambda *_a, **_k: object_controls_minio_service.QuarantineTagWrite("absent"),
    )
    monkeypatch.setattr(
        "app.services.storage.storage_presign_identity.presign_identity_available", lambda: True
    )
    monkeypatch.setattr(
        "app.services.takedown.media_revocation_cache.remove_cache_copies", lambda *_a, **_k: []
    )
    row = MediaFile(
        filename="a.avi",
        storage_path=f"user_{admin_user.id}/f/a.avi",
        content_type="video/x-msvideo",
        file_size=10,
        user_id=admin_user.id,
        status="completed",
    )
    db_session.add(row)
    db_session.commit()

    quarantine_file(
        db_session,
        row,
        actor=TakedownActor.platform(admin_user),
        reason="dmca",
        legal_hold=False,
        operator_action_reason="operator action (test)",
    )

    assert queued == [str(row.uuid)]


def test_a_track_change_queues_the_cache_purge(queued, monkeypatch):
    from app.api.endpoints.files.audio_track import TrackChange
    from app.api.endpoints.files.audio_track import drop_stale_track_artifacts

    def _no_storage(*_a, **_k):
        raise RuntimeError("storage is not part of this test")

    monkeypatch.setattr("app.services.storage.minio_bucket_admin.MinIOService", _no_storage)

    drop_stale_track_artifacts(
        TrackChange(file_id=1, file_uuid=FILE_UUID, filename="a.mkv", rendition=None)
    )

    assert queued == [FILE_UUID]
