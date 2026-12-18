"""A transient engine error during redaction waits for the role; it never refuses forever.

Before: the toxicity or PII call raising ``EngineError(UNAVAILABLE)`` (engine loading or
draining) marked the detector FAILED, the file ``redaction_status=failed``, and ``llm_guard``
turned that into a NON-retryable refusal: summarization, speaker-ID and topic extraction for the
file were broken for good, with nobody re-running the scan.

Now the scan stays ``pending`` (the guard defers on it), the task retries on the engine-role
backoff, parks as ``waiting`` and ``system.health_check``'s re-drive finishes it when the role is
ready. A failure that is not "the role is not serving" still ends ``failed``, fail-closed.
"""

from __future__ import annotations

import contextlib
import uuid as uuid_pkg
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.core import redaction_defaults
from app.core.enums import FileStatus
from app.engine_client.errors import EngineError
from app.models.media import MediaFile
from app.models.task import Task
from app.models.transcript_segment import TranscriptSegment
from tests.unit.support._fake_liveness_redis import install_fake_redis

pytestmark = pytest.mark.unit

#: ``ENGINE_ROLE_MAX_RETRIES``: one first attempt plus this many retries before the row waits.
MAX_RETRIES = 6


class FakeTextEngine:
    """Toxicity answers UNAVAILABLE (or a bad-input error) until ``recover()``."""

    def __init__(self, error: Exception) -> None:
        self.error: Exception | None = error
        self.calls = 0

    def recover(self) -> None:
        self.error = None

    def score_texts(self, texts: list[str], _language: str | None) -> list[dict | None]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return [None] * len(texts)

    def healthz(self, _base_url: str | None = None) -> dict[str, Any]:
        role = {"state": "ready"} if self.error is None else {"state": "failed"}
        return {
            "state": "ready",
            "features": ["text.classify"],
            "roles": {"text.classify": role, "text.pii": {"state": "ready"}},
        }


def _unavailable() -> EngineError:
    return EngineError("loading", status="UNAVAILABLE", retry_after_s=5.0)


def _file(db, user) -> MediaFile:
    row = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=user.id,
        filename="w.mp4",
        storage_path="test/w.mp4",
        content_type="video/mp4",
        file_size=1000,
        status=FileStatus.COMPLETED,
        language="en",
    )
    db.add(row)
    db.commit()
    db.add(
        TranscriptSegment(
            uuid=uuid_pkg.uuid4(),
            media_file_id=row.id,
            start_time=0.0,
            end_time=1.0,
            text="hello there",
        )
    )
    db.commit()
    db.refresh(row)
    return row


def _world(db_session, normal_user, monkeypatch, error: Exception):
    install_fake_redis(monkeypatch)
    engine = FakeTextEngine(error)
    media = _file(db_session, normal_user)

    @contextlib.contextmanager
    def shared_scope():
        yield db_session
        db_session.commit()

    from app.services.jobs import task_status
    from app.tasks.redaction.redaction_task import redaction_detect_task

    real_create = task_status.create_task_record

    def create_or_reuse(db, celery_task_id, *args: Any) -> Task:
        existing: Task | None = db.get(Task, celery_task_id)
        return existing if existing is not None else real_create(db, celery_task_id, *args)

    def redispatch(*, kwargs: dict, task_id: str, **_options: Any) -> None:
        redaction_detect_task.apply(kwargs=kwargs, task_id=task_id)

    patches = [
        patch("app.db.session_utils.session_scope", shared_scope),
        patch("app.services.redaction.detectors.toxicity.score_texts", engine.score_texts),
        patch(
            "app.services.redaction.detectors.pii_engine.detect_pii_batch",
            side_effect=lambda items, *_a, **_k: [[] for _ in items],
        ),
        patch("app.services.jobs.task_status.create_task_record", side_effect=create_or_reuse),
        patch("app.services.files.post_processing_status.report"),
        patch("app.services.notifications.notification_service.send_task_notification"),
        patch("app.legal.processing_gate.check_processing_allowed_for_file", return_value=None),
        patch("app.engine_client.health.engine_health", side_effect=engine.healthz),
        patch.object(redaction_detect_task, "apply_async", side_effect=redispatch),
    ]
    return engine, media, patches, redaction_detect_task


def _status(db, media: MediaFile) -> str | None:
    db.refresh(media)
    return media.redaction_status


def test_transient_engine_error_leaves_scan_pending_and_raises_waiting(
    db_session, normal_user, monkeypatch
):
    from app.services.redaction.engine_waiting import RedactionEngineWaitingError
    from app.services.redaction.service import RedactionService

    _engine, media, patches, _task = _world(db_session, normal_user, monkeypatch, _unavailable())
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        with pytest.raises(RedactionEngineWaitingError) as raised:
            RedactionService.detect_and_store(db_session, media.id)

    assert raised.value.unavailable.role.value == "text.classify"
    assert _status(db_session, media) == redaction_defaults.REDACTION_STATUS_PENDING


def test_permanent_failure_still_fails_closed(db_session, normal_user, monkeypatch):
    from app.services.redaction.service import RedactionService

    _engine, media, patches, _task = _world(
        db_session, normal_user, monkeypatch, ValueError("bad model output")
    )
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        result = RedactionService.detect_and_store(db_session, media.id)

    assert result["status"] == "failed"
    assert _status(db_session, media) == redaction_defaults.REDACTION_STATUS_FAILED


def test_guard_waits_while_the_scan_is_pending_rather_than_refusing(
    db_session, normal_user, monkeypatch
):
    from app.services.redaction import llm_guard
    from app.services.redaction.engine_waiting import RedactionEngineWaitingError
    from app.services.redaction.service import RedactionService

    _engine, media, patches, _task = _world(db_session, normal_user, monkeypatch, _unavailable())
    cfg = MagicMock(enabled=True, redact_before_llm=True)
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        stack.enter_context(patch.object(llm_guard, "resolve_effective_config", return_value=cfg))
        with pytest.raises(RedactionEngineWaitingError):
            RedactionService.detect_and_store(db_session, media.id)
        db_session.refresh(media)
        with pytest.raises(llm_guard.RedactionNotReadyError) as refused:
            llm_guard.resolve_llm_masking(db_session, media, egress="local")

    assert refused.value.retryable is True


def test_task_retries_parks_waiting_and_a_redrive_completes_it(
    db_session, normal_user, monkeypatch
):
    from app.services.engine_roles.redrive import redrive_waiting
    from app.tasks.engine_roles.engine_role_targets import redrive_targets

    engine, media, patches, task = _world(db_session, normal_user, monkeypatch, _unavailable())
    task_id = f"rw-{uuid_pkg.uuid4()}"
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        result = task.apply(
            kwargs={"file_id": media.id, "user_id": normal_user.id}, task_id=task_id
        ).get(disable_sync_subtasks=False)

        assert engine.calls == 1 + MAX_RETRIES
        assert result["status"] == "waiting"
        row = db_session.get(Task, task_id, populate_existing=True)
        assert row is not None and row.status == "waiting"
        assert str(row.error_message).endswith("[text.classify/not_ready]")
        assert _status(db_session, media) == redaction_defaults.REDACTION_STATUS_PENDING

        engine.recover()
        summary = redrive_waiting(db_session, redrive_targets(), spacing_s=0)

    assert summary["redriven"] == 1
    assert _status(db_session, media) == redaction_defaults.REDACTION_STATUS_DONE
    done = db_session.get(Task, task_id, populate_existing=True)
    assert done is not None and done.status == "completed"
