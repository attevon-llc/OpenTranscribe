"""The scratch janitor and the per-file enrichment tasks, called through their task objects.

Each task is a shell over logic tested elsewhere; pinned here is the shell: what it returns,
what it records and tells the user, and that a failure is reported rather than lost.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.tasks.files import analytics
from app.tasks.files import cleanup
from app.tasks.ingest_artifacts import ingest_artifacts_task
from app.tasks.tags import auto_labeling
from app.utils import scratch_volume

pytestmark = pytest.mark.unit

DB = object()


@contextmanager
def _session():
    yield DB


@pytest.fixture(autouse=True)
def _no_post_processing_lookup(monkeypatch):
    monkeypatch.setattr("app.services.files.post_processing_status.resolve_file", lambda **k: None)


def test_the_scratch_janitor_removes_only_directories_older_than_the_ttl(tmp_path, monkeypatch):
    monkeypatch.setattr(scratch_volume, "SCRATCH_DIR", tmp_path)
    monkeypatch.setattr(scratch_volume, "_scratch_is_shared", lambda: True)
    stale, fresh = tmp_path / "stale-uuid", tmp_path / "fresh-uuid"
    stale.mkdir()
    fresh.mkdir()
    old = time.time() - 7200
    os.utime(stale, (old, old))

    result = cleanup.scratch_janitor.run(ttl_seconds=3600)

    assert result == {"removed": 1, "errors": 0, "ttl_seconds": 3600}
    assert not stale.exists()
    assert fresh.exists()


def test_the_scratch_janitor_defaults_to_the_volume_ttl(tmp_path, monkeypatch):
    monkeypatch.setattr(scratch_volume, "SCRATCH_DIR", tmp_path)
    monkeypatch.setattr(scratch_volume, "_scratch_is_shared", lambda: True)

    assert cleanup.scratch_janitor.run()["ttl_seconds"] == scratch_volume.DEFAULT_TTL_SECONDS


def test_analyze_transcript_marks_the_task_completed_on_success(monkeypatch):
    statuses: list[tuple] = []
    monkeypatch.setattr(analytics, "session_scope", _session)
    monkeypatch.setattr(
        "app.services.access.uuid_helpers.get_file_by_uuid",
        lambda db, uuid: SimpleNamespace(id=9, user_id=3, filename="a.wav"),
    )
    monkeypatch.setattr("app.services.jobs.task_status.create_task_record", lambda *a: None)
    monkeypatch.setattr(
        "app.services.jobs.task_status.update_task_status",
        lambda db, task_id, status, **kw: statuses.append((status, kw)),
    )
    compute = MagicMock(return_value=True)
    monkeypatch.setattr(analytics.AnalyticsService, "compute_and_save_analytics", compute)

    result = analytics.analyze_transcript_task.run("file-uuid")

    assert result == {"status": "success", "file_id": 9}
    compute.assert_called_once_with(DB, 9)
    assert statuses[-1][0] == "completed"
    assert statuses[-1][1]["completed"] is True


def test_analyze_transcript_records_a_failed_computation_and_returns_the_error(monkeypatch):
    statuses: list[tuple] = []
    monkeypatch.setattr(analytics, "session_scope", _session)
    monkeypatch.setattr(
        "app.services.access.uuid_helpers.get_file_by_uuid",
        lambda db, uuid: SimpleNamespace(id=9, user_id=3, filename="a.wav"),
    )
    monkeypatch.setattr("app.services.jobs.task_status.create_task_record", lambda *a: None)
    monkeypatch.setattr(
        "app.services.jobs.task_status.update_task_status",
        lambda db, task_id, status, **kw: statuses.append((status, kw)),
    )
    monkeypatch.setattr(
        analytics.AnalyticsService, "compute_and_save_analytics", MagicMock(return_value=False)
    )

    result = analytics.analyze_transcript_task.run("file-uuid")

    assert result["status"] == "error"
    assert "Failed to compute analytics for file 9" in result["message"]
    assert statuses[-1][0] == "failed"


def test_generate_file_facts_reports_a_file_without_segments_as_skipped(monkeypatch):
    monkeypatch.setattr(ingest_artifacts_task, "session_scope", _session)
    monkeypatch.setattr(
        ingest_artifacts_task,
        "resolve_for_file",
        lambda db, file_id: SimpleNamespace(source=SimpleNamespace(value="filename")),
    )
    monkeypatch.setattr(ingest_artifacts_task, "generate_file_artifacts", lambda db, fid, **k: None)

    result = ingest_artifacts_task.generate_file_facts_task.run(5)

    assert result == {
        "status": "skipped",
        "file_id": 5,
        "reason": "no_segments",
        "recorded_date_source": "filename",
    }


def test_generate_file_facts_returns_the_counts_of_the_row_it_wrote_and_marks_the_timing(
    monkeypatch,
):
    marks: list[tuple] = []
    monkeypatch.setattr(ingest_artifacts_task, "session_scope", _session)
    monkeypatch.setattr(ingest_artifacts_task, "resolve_for_file", lambda db, file_id: None)
    seen: dict = {}

    def generate(db, file_id, **kwargs):
        seen.update(kwargs, file_id=file_id)
        return SimpleNamespace(section_count=4, digest_word_count=120, generation_ms=None)

    monkeypatch.setattr(ingest_artifacts_task, "generate_file_artifacts", generate)
    monkeypatch.setattr(ingest_artifacts_task.benchmark_timing, "mark", lambda *a: marks.append(a))

    result = ingest_artifacts_task.generate_file_facts_task.run(5, force=True, pipeline_task_id="p")

    assert result == {
        "recorded_date_source": None,
        "status": "success",
        "file_id": 5,
        "sections": 4,
        "digest_words": 120,
        "generation_ms": 0,
    }
    assert seen == {"force": True, "file_id": 5}
    assert marks == [("p", "file_facts_start"), ("p", "file_facts_end")]


def test_generate_file_facts_marks_the_end_even_when_generation_raises(monkeypatch):
    marks: list[tuple] = []
    monkeypatch.setattr(ingest_artifacts_task, "session_scope", _session)
    monkeypatch.setattr(ingest_artifacts_task, "resolve_for_file", lambda db, file_id: None)

    def boom(db, file_id, **kwargs):
        raise RuntimeError("db gone")

    monkeypatch.setattr(ingest_artifacts_task, "generate_file_artifacts", boom)
    monkeypatch.setattr(ingest_artifacts_task.benchmark_timing, "mark", lambda *a: marks.append(a))

    with pytest.raises(RuntimeError, match="db gone"):
        ingest_artifacts_task.generate_file_facts_task.run(5, pipeline_task_id="p")

    assert marks[-1] == ("p", "file_facts_end")


def _grouping(monkeypatch, settings: dict, group=None):
    notes: list[str] = []
    monkeypatch.setattr(auto_labeling, "session_scope", _session)
    monkeypatch.setattr(
        "app.services.tags.auto_label_settings.get_user_auto_label_settings",
        lambda db, user_id: settings,
    )
    service = MagicMock()
    if group is not None:
        service.group_batch_by_topics.side_effect = group
    monkeypatch.setattr("app.services.tags.auto_label_service.AutoLabelService", lambda db: service)
    monkeypatch.setattr(
        auto_labeling,
        "send_auto_label_notification",
        lambda **kwargs: notes.append(kwargs["status"]),
    )
    return service, notes


def test_batch_grouping_is_skipped_when_the_user_turned_it_off(monkeypatch):
    service, notes = _grouping(monkeypatch, {"enabled": True, "bulk_grouping_enabled": False})

    assert auto_labeling.group_batch_files_task.run(1, 2) == {
        "status": "skipped",
        "reason": "disabled",
    }
    service.group_batch_by_topics.assert_not_called()
    assert notes == []


def test_batch_grouping_notifies_start_and_result(monkeypatch):
    service, notes = _grouping(
        monkeypatch,
        {"enabled": True, "bulk_grouping_enabled": True},
        group=lambda batch_id, user_id: {"collections_created": 2},
    )

    result = auto_labeling.group_batch_files_task.run(1, 2)

    assert result == {"status": "completed", "collections_created": 2}
    assert notes == ["processing", "completed"]


def test_batch_grouping_tells_the_user_when_grouping_fails(monkeypatch):
    def fail(batch_id, user_id):
        raise RuntimeError("llm down")

    _, notes = _grouping(monkeypatch, {"enabled": True, "bulk_grouping_enabled": True}, group=fail)

    result = auto_labeling.group_batch_files_task.run(1, 2)

    assert result == {"status": "failed", "error": "llm down"}
    assert notes == ["processing", "failed"]
