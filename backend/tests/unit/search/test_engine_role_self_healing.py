"""A task that needs an engine role heals by itself: bounded retries, a visible wait, a re-drive.

With the engine on by default, it once could not load its embedding model and answered
``POST /v1/embeddings`` with 503. ``index_transcript_search`` retried for six hours, the sweep
then started it over, the user saw nothing, and nothing recovered when the engine did.

The engine here is a fake whose embeddings answer 503 (with ``Retry-After``) until it is
"recovered" and whose ``/healthz`` carries the per-role ``roles`` object. The search-indexing
task runs for real (Celery eager ``apply``, which also runs its ``self.retry`` chain), against
real ``task`` rows; only OpenSearch, the media metadata and the privacy read are faked.
"""

from __future__ import annotations

import contextlib
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from typing import Any
from unittest.mock import patch

import pytest

from app.core.config import settings
from app.models.media import MediaFile
from app.models.task import Task
from app.models.transcript_segment import TranscriptSegment
from app.services.embeddings.types import EmbeddingProviderError
from app.services.search.file_index_metadata import FileIndexMetadata
from tests.unit.support._fake_liveness_redis import install_fake_redis

pytestmark = pytest.mark.unit

#: ``ENGINE_ROLE_MAX_RETRIES``: one first attempt plus this many retries before the row waits.
MAX_RETRIES = 6


class FakeEngine:
    """An engine whose search-embedding model failed to load, until ``recover()``."""

    def __init__(self, *, reports_ready_while_failing: bool = False) -> None:
        self.serving = False
        self.reports_ready_while_failing = reports_ready_while_failing
        self.embed_calls = 0
        self.indexed_runs = 0

    def recover(self) -> None:
        self.serving = True

    def embed(self) -> None:
        self.embed_calls += 1
        if not self.serving:
            raise EmbeddingProviderError(
                "Embedding server answered 503", reason="http_503", retry_after_s=5.0
            )

    def healthz(self, _base_url: str | None = None) -> dict[str, Any]:
        ready = self.serving or self.reports_ready_while_failing
        role = {"state": "ready"} if ready else {"state": "failed", "reason": "load failed"}
        return {"state": "ready", "features": ["text.embed"], "roles": {"text.embed": role}}


class _Indexer:
    def __init__(self, engine: FakeEngine) -> None:
        self.engine = engine

    def index_transcript_chunks(self, **_kwargs: Any) -> dict[str, Any]:
        self.engine.embed()
        self.engine.indexed_runs += 1
        return {"chunk_count": 1}


def _completed_file(db, user) -> MediaFile:
    file_uuid = uuid_pkg.uuid4()
    row = MediaFile(
        uuid=file_uuid,
        filename=f"{file_uuid}.wav",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=1024,
        user_id=user.id,
        status="completed",
        completed_at=datetime.now(UTC),
    )
    db.add(row)
    db.commit()
    db.add(
        TranscriptSegment(
            uuid=uuid_pkg.uuid4(), media_file_id=row.id, start_time=0.0, end_time=1.0, text="hi"
        )
    )
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def world(db_session, normal_user, monkeypatch):
    """The fake engine wired in, real task rows, and a way to run the indexing task."""
    import app.services.engine_roles.redrive  # noqa: F401 - import before get_redis is patched
    from app.tasks.search.search_indexing_task import index_transcript_search_task

    install_fake_redis(monkeypatch)
    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_REMOTE_URLS", "")
    engine = FakeEngine()
    media = _completed_file(db_session, normal_user)
    task_id = f"sh-{uuid_pkg.uuid4()}"

    @contextlib.contextmanager
    def shared_scope():
        yield db_session
        db_session.commit()

    meta = FileIndexMetadata(
        title="t",
        tag_names=(),
        upload_time=None,
        language="en",
        content_type="audio/wav",
        duration=1.0,
        file_size=1,
        collection_ids=(),
        accessible_user_ids=(normal_user.id,),
        organization_id=None,
        availability="available",
    )
    kwargs = {"file_id": media.id, "file_uuid": str(media.uuid), "user_id": normal_user.id}

    def run(tid: str = task_id) -> Any:
        return index_transcript_search_task.apply(kwargs=kwargs, task_id=tid).get(
            disable_sync_subtasks=False
        )

    def redispatch(*, kwargs: dict, task_id: str, **_options: Any) -> None:
        index_transcript_search_task.apply(kwargs=kwargs, task_id=task_id)

    from app.services.jobs import task_status

    real_create = task_status.create_task_record

    def create_or_reuse(db, celery_task_id, *args: Any) -> Task:
        # A retry (and a re-drive) runs under the row's own id. In production the insert's
        # primary-key conflict takes create_task_record's reuse path; under the savepoint
        # harness its rollback would also roll back the row it means to reuse.
        existing: Task | None = db.get(Task, celery_task_id)
        return existing if existing is not None else real_create(db, celery_task_id, *args)

    with (
        patch("app.db.session_utils.session_scope", shared_scope),
        patch(
            "app.services.search.indexing_service.TranscriptIndexingService",
            side_effect=lambda: _Indexer(engine),
        ),
        patch("app.services.jobs.task_status.create_task_record", side_effect=create_or_reuse),
        patch("app.services.opensearch_service.index_transcript"),
        patch("app.services.search.pipelines.reset_neural_pipeline_state"),
        patch("app.services.search.index_inputs.requeue_if_inputs_moved"),
        patch("app.services.privacy.gates.voiceprints_allowed", return_value=False),
        patch.object(FileIndexMetadata, "from_media_file", return_value=meta),
        patch("app.services.files.post_processing_status.report"),
        patch("app.engine_client.health.engine_health", side_effect=engine.healthz),
        patch.object(index_transcript_search_task, "apply_async", side_effect=redispatch),
    ):
        yield engine, run, task_id, db_session


def _row(db, task_id: str) -> Task:
    row: Task | None = db.get(Task, task_id, populate_existing=True)
    assert row is not None
    return row


def _message(db, task_id: str) -> str:
    message = _row(db, task_id).error_message
    assert message is not None
    return message


def test_unloaded_embedder_ends_waiting_after_bounded_retries(world):
    engine, run, task_id, db = world

    result = run()

    # One attempt plus the bounded retries, then a visible, persisted wait: no 6 h horizon.
    assert engine.embed_calls == 1 + MAX_RETRIES
    assert result["status"] == "waiting"
    row = _row(db, task_id)
    assert row.status == "waiting"
    assert _message(db, task_id).startswith("Waiting for search embeddings: ")
    assert _message(db, task_id).endswith("[text.embed/not_ready]")


def test_recovered_engine_is_redriven_once_and_completes(world):
    from app.services.engine_roles.redrive import redrive_waiting
    from app.tasks.engine_roles.engine_role_targets import redrive_targets

    engine, run, task_id, db = world
    run()
    calls_while_down = engine.embed_calls

    # Still down: the health check leaves it waiting and sends nothing to the engine.
    assert redrive_waiting(db, redrive_targets())["redriven"] == 0
    assert engine.embed_calls == calls_while_down
    assert _row(db, task_id).status == "waiting"

    engine.recover()
    summary = redrive_waiting(db, redrive_targets())

    assert summary["redriven"] == 1
    row = _row(db, task_id)
    assert row.status == "completed"
    # Exactly one successful index run: the re-drive sent the task once, on the same row.
    assert engine.indexed_runs == 1
    assert db.query(Task).filter(Task.media_file_id == row.media_file_id).count() == 1

    # A second health-check pass finds nothing to do.
    assert redrive_waiting(db, redrive_targets()) == {
        "redriven": 0,
        "gave_up": 0,
        "dispatch_failed": 0,
        "still_waiting": 0,
    }
    assert engine.indexed_runs == 1


def test_role_that_reports_ready_but_keeps_failing_stops_at_the_ceiling(world):
    from app.services.engine_roles.redrive import redrive_waiting
    from app.tasks.engine_roles.engine_role_targets import redrive_targets

    engine, run, task_id, db = world
    engine.reports_ready_while_failing = True
    run()

    passes = [redrive_waiting(db, redrive_targets()) for _ in range(6)]

    # Three re-drives, each a bounded attempt chain; the fourth pass gives up for good.
    assert [p["redriven"] for p in passes] == [1, 1, 1, 0, 0, 0]
    assert [p["gave_up"] for p in passes] == [0, 0, 0, 1, 0, 0]
    assert engine.embed_calls == 4 * (1 + MAX_RETRIES)
    row = _row(db, task_id)
    assert row.status == "failed"
    assert _message(db, task_id).startswith("Stopped waiting for search embeddings")


def test_waiting_file_is_left_to_the_redrive_by_the_sweep_and_recovery(world, db_session):
    from app.services.search.index_retry import count_files_awaiting_index
    from app.services.search.index_retry import find_files_awaiting_reindex

    engine, run, task_id, db = world
    run()
    media_file_id = _row(db, task_id).media_file_id

    ids = [f for f, _u, _o in find_files_awaiting_reindex(db, limit=1000)]
    assert media_file_id not in ids
    # Still counted as not searchable.
    assert count_files_awaiting_index(db) >= 1


def test_sweep_pauses_while_the_embedder_cannot_serve(world, normal_user, monkeypatch):
    from unittest.mock import MagicMock

    from app.tasks.search.search_index_sweep_task import run_search_index_sweep

    engine, _run, _task_id, db = world
    failed = _completed_file(db, normal_user)
    db.add(
        Task(
            id=str(uuid_pkg.uuid4()),
            user_id=normal_user.id,
            media_file_id=failed.id,
            task_type="search_indexing",
            status="failed",
            progress=0.0,
            updated_at=datetime.now(UTC),
        )
    )
    db.commit()
    monkeypatch.setattr(settings, "OPENSEARCH_ENABLED", True)
    dispatch = MagicMock(return_value=True)

    with patch("app.services.search.reindex_dispatch.dispatch_transcript_reindex", dispatch):
        paused = run_search_index_sweep(db)
        engine.recover()
        resumed = run_search_index_sweep(db)

    # Re-sending while the embedder is down only re-spends every file's retries.
    assert paused == {"status": "skipped", "reason": "embedder_not_ready"}
    assert resumed["status"] == "ok"
    assert failed.id in [c.kwargs["file_id"] for c in dispatch.call_args_list]


@pytest.fixture
def voiceprint_world(db_session, normal_user, monkeypatch):
    """The voiceprint stage against an engine whose ``Embed`` answers UNAVAILABLE."""
    from app.engine_client.errors import engine_error_for
    from app.services.jobs import task_status
    from app.tasks.speakers import speaker_embedding_task as mod

    install_fake_redis(monkeypatch)
    media = _completed_file(db_session, normal_user)
    pipeline_id = f"run-{uuid_pkg.uuid4()}"
    db_session.add(
        Task(
            id=pipeline_id,
            user_id=normal_user.id,
            media_file_id=media.id,
            task_type="transcription",
            status="in_progress",
            progress=0.9,
            updated_at=datetime.now(UTC),
        )
    )
    db_session.commit()
    real_create = task_status.create_task_record

    @contextlib.contextmanager
    def shared_scope():
        yield db_session
        db_session.commit()

    def create_or_reuse(db, celery_task_id, *args: Any) -> Task:
        existing: Task | None = db.get(Task, celery_task_id)
        return existing if existing is not None else real_create(db, celery_task_id, *args)

    calls = {"embed": 0}

    def unavailable(_inputs: Any) -> Any:
        calls["embed"] += 1
        raise engine_error_for("UNAVAILABLE")

    with (
        patch.object(mod, "session_scope", shared_scope),
        patch("app.db.session_utils.session_scope", shared_scope),
        patch("app.services.jobs.task_status.create_task_record", side_effect=create_or_reuse),
        patch.object(mod, "voiceprints_allowed", return_value=True),
        patch.object(mod, "_extract_aggregated_embeddings", side_effect=unavailable),
        patch("app.services.storage.temp_audio.cleanup_temp_audio"),
    ):
        yield mod.extract_speaker_embeddings_task, media, pipeline_id, calls, db_session


def test_voiceprint_stage_waits_for_the_engine_and_closes_the_run(voiceprint_world):
    task, media, pipeline_id, calls, db = voiceprint_world
    stage_id = f"vp-{uuid_pkg.uuid4()}"

    result = task.apply(
        kwargs={"file_uuid": str(media.uuid), "pipeline_task_id": pipeline_id},
        task_id=stage_id,
    ).get(disable_sync_subtasks=False)

    assert calls["embed"] == 1 + MAX_RETRIES
    assert result == {"status": "waiting", "waiting_for": "embed.windows"}
    stage = _row(db, stage_id)
    assert stage.status == "waiting"
    assert _message(db, stage_id).endswith("[embed.windows/not_ready]")
    # The transcript is saved, so the run itself completes; only the voiceprints are late.
    assert _row(db, pipeline_id).status == "completed"


def test_giving_up_moves_the_row_through_the_task_state_machine(world, caplog):
    """The re-drive's ``waiting -> failed`` is ``task_status.settle_task_row_if`` (D-007 review).

    It used to be a conditional UPDATE in ``redrive_queries``, a second task-status writer
    outside the state machine.
    """
    import logging

    from app.services.engine_roles.redrive import redrive_waiting
    from app.services.jobs import task_status
    from app.tasks.engine_roles.engine_role_targets import redrive_targets

    engine, run, task_id, db = world
    engine.reports_ready_while_failing = True
    run()
    caplog.set_level(logging.DEBUG, logger=task_status.__name__)

    passes = [redrive_waiting(db, redrive_targets()) for _ in range(4)]

    assert [p["gave_up"] for p in passes] == [0, 0, 0, 1]
    moves = [r.getMessage() for r in caplog.records if r.name == task_status.__name__]
    assert f"Task {task_id} state change: waiting -> failed" in moves
