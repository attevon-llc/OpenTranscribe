"""A failed read of the LLM settings fails speaker identification; it is not a success.

The service used to be resolved inside the ``try`` that turns a provider fault into empty
predictions, so a database outage was stored as "succeeded, 0 suggestions": nothing to
review and nothing telling anyone to run it again.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError

from app.models.task import Task as TaskModel
from tests.unit.support._session_lifetime_trackers import ScopeTracker
from tests.unit.support._session_lifetime_trackers import make_transcribed_file

LEAK_MARKER = "SELECT secret_column FROM user_llm_settings"


@pytest.fixture
def identification_task(db_session, monkeypatch):
    from app.tasks.speakers import speaker_identification_task as sid

    tracker = ScopeTracker(db_session)
    monkeypatch.setattr(sid, "session_scope", tracker.scope)
    monkeypatch.setattr(sid, "resolve_llm_masking", lambda db, media_file, egress: None)
    # The status report and the takedown check open their own sessions, which cannot see
    # this test's savepoint-isolated rows.
    monkeypatch.setattr("app.services.files.post_processing_status.report", lambda *a, **kw: False)
    monkeypatch.setattr(
        "app.services.files.file_availability.is_notification_suppressed", lambda *a, **kw: False
    )

    def _unreadable(user_id, task=None):
        raise OperationalError(LEAK_MARKER, {}, Exception("connection reset"))

    monkeypatch.setattr(sid.LLMService, "create_from_user_settings", _unreadable)
    return sid.identify_speakers_llm_task


def test_a_settings_outage_marks_speaker_identification_failed(
    db_session, normal_user, identification_task
):
    media_file, _ = make_transcribed_file(db_session, normal_user)

    result = identification_task.apply(args=[str(media_file.uuid)]).get()

    assert result["status"] == "error", result
    db_session.expire_all()
    task_row = db_session.query(TaskModel).filter(TaskModel.media_file_id == media_file.id).one()
    assert task_row.status == "failed"
    assert task_row.error_message == "OperationalError"
    assert LEAK_MARKER not in str(result)


def test_a_failed_redaction_deferral_records_a_database_error_by_class_name(
    db_session, normal_user, identification_task, monkeypatch
):
    """The not-ready branch re-reports whatever the deferral raised; SQL text must not leak."""
    from app.tasks.speakers import speaker_identification_task as sid

    media_file, _ = make_transcribed_file(db_session, normal_user)

    def _not_ready(*_a, **_kw):
        from app.services.redaction.llm_guard import RedactionNotReadyError

        raise RedactionNotReadyError("spans not cached", retryable=True)

    def _defer_fails(task, exc, **kw):
        raise OperationalError(LEAK_MARKER, {}, Exception("connection reset"))

    monkeypatch.setattr(sid, "_load_identification_inputs", _not_ready)
    monkeypatch.setattr(sid, "defer_for_redaction", _defer_fails)
    recorded: list[str] = []
    monkeypatch.setattr(sid, "_mark_identification_failed", lambda tid, msg: recorded.append(msg))

    result = identification_task.apply(args=[str(media_file.uuid)]).get()

    assert result["status"] == "error", result
    assert result["message"] == "OperationalError"
    assert recorded == ["OperationalError"]
    assert LEAK_MARKER not in str(result)
