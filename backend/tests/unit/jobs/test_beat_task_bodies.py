"""Beat and dispatch tasks that are shells over services, called through their task objects.

Pinned for each: what it hands the service, what it returns, the lock or condition that makes it
do nothing, and the cleanup that must run even when the work fails.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.tasks.audit import audit_outbox_relay
from app.tasks.live import live_assembly
from app.tasks.privacy import privacy_export_task
from app.tasks.redaction import redaction_media_task
from app.tasks.search import search_maintenance_task
from app.tasks.speakers import speaker_profile_sync_task
from app.tasks.transcription import postprocess
from app.tasks.watch_sources import watch_source_tasks
from tests.unit.support._fake_task_lock import install_task_lock

pytestmark = pytest.mark.unit

DB = object()


@contextmanager
def _session():
    yield DB


# ---------------------------------------------------------------- audit.outbox_relay


def _relay_result(claimed=0, sent=0, already=0, retrying=0, rejected=0):
    return SimpleNamespace(
        claimed=claimed,
        sent=sent,
        already_in_sink=already,
        retrying=retrying,
        rejected=rejected,
    )


def test_the_outbox_relay_runs_passes_until_a_short_page_then_prunes_and_reports(monkeypatch):
    from app.core.constants.audit import AUDIT_OUTBOX_BATCH_SIZE
    from app.services.audit import audit_outbox

    pages = iter(
        [
            _relay_result(claimed=AUDIT_OUTBOX_BATCH_SIZE, sent=AUDIT_OUTBOX_BATCH_SIZE),
            _relay_result(claimed=3, sent=2, already=1),
            _relay_result(claimed=99, sent=99),  # never reached
        ]
    )
    monkeypatch.setattr(audit_outbox, "relay", lambda: next(pages))
    monkeypatch.setattr(audit_outbox, "prune_sent", lambda db: 7)
    monkeypatch.setattr(audit_outbox, "update_stuck_gauge", lambda: 0)
    monkeypatch.setattr("app.db.session_utils.session_scope", _session)

    result = audit_outbox_relay.audit_outbox_relay.run()

    assert result == {
        "sent": AUDIT_OUTBOX_BATCH_SIZE + 2,
        "already_in_sink": 1,
        "retrying": 0,
        "rejected": 0,
        "pruned": 7,
        "stuck": 0,
    }


def test_the_outbox_relay_stops_after_a_pass_that_retried_and_logs_stuck_events(
    monkeypatch, caplog
):
    from app.core.constants.audit import AUDIT_OUTBOX_BATCH_SIZE
    from app.services.audit import audit_outbox

    calls: list[int] = []

    def relay():
        calls.append(1)
        return _relay_result(claimed=AUDIT_OUTBOX_BATCH_SIZE, retrying=2)

    monkeypatch.setattr(audit_outbox, "relay", relay)
    monkeypatch.setattr(audit_outbox, "prune_sent", lambda db: 0)
    monkeypatch.setattr(audit_outbox, "update_stuck_gauge", lambda: 4)
    monkeypatch.setattr("app.db.session_utils.session_scope", _session)

    with caplog.at_level("ERROR", logger=audit_outbox_relay.logger.name):
        result = audit_outbox_relay.audit_outbox_relay.run()

    assert len(calls) == 1, "a pass that retried a row ends the run (rows back off)"
    assert result["retrying"] == 2 and result["stuck"] == 4
    assert any("not in the audit sink" in r.message for r in caplog.records)


# ---------------------------------------------------------------- privacy.export_build


def test_the_export_task_runs_the_export_and_marks_the_last_attempt(monkeypatch):
    seen: list[tuple] = []

    def run_export(export_uuid, final_attempt):
        seen.append((export_uuid, final_attempt))
        return {"status": "ready"}

    monkeypatch.setattr(privacy_export_task.runner, "run_export", run_export)

    assert privacy_export_task.privacy_export_build_task.run("u-1") == {"status": "ready"}
    assert seen == [("u-1", False)], "the first attempt is not the final one"


def test_the_export_task_marks_the_row_failed_when_it_runs_past_its_time_limit(monkeypatch):
    from celery.exceptions import SoftTimeLimitExceeded

    failed: list[tuple] = []

    def overrun(export_uuid, final_attempt):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(privacy_export_task.runner, "run_export", overrun)
    monkeypatch.setattr("app.db.session_utils.session_scope", _session)
    export_uuid = "5b0c1f7e-3a52-4c1d-9a55-0f2d4f1f6a10"
    monkeypatch.setattr(
        "app.services.privacy.export_queries.get_by_uuid",
        lambda db, uuid: SimpleNamespace(id=12),
    )
    monkeypatch.setattr(
        "app.services.privacy.export_queries.mark_failed",
        lambda db, row_id, code: failed.append((row_id, code)),
    )

    result = privacy_export_task.privacy_export_build_task.run(export_uuid)

    assert result == {"status": "failed", "code": "timeout"}
    assert failed == [(12, "timeout")]


# ---------------------------------------------------------------- live.assemble_archive


def test_the_live_assembly_task_hands_the_run_its_session_factory_and_returns_the_outcome(
    monkeypatch,
):
    seen: list[tuple] = []

    def run(factory, session_uuid, dispatch, notify):
        seen.append((factory, session_uuid, dispatch, notify))
        return "assembled"

    monkeypatch.setattr(live_assembly.assembly_run, "run", run)

    assert live_assembly.assemble_live_archive.run("sess-1") == {"outcome": "assembled"}
    [(factory, session_uuid, dispatch, notify)] = seen
    assert factory is live_assembly.session_scope
    assert session_uuid == "sess-1"
    assert dispatch == live_assembly.PORTS.dispatch
    assert notify is live_assembly.notify_assembly_failed


# ---------------------------------------------------------------- neural_search_bootstrap


def test_the_neural_bootstrap_task_returns_the_tick_result_under_its_lock(monkeypatch):
    keys = install_task_lock(monkeypatch)
    monkeypatch.setattr(
        "app.services.search.neural_bootstrap.run_bootstrap_tick", lambda: {"state": "healthy"}
    )

    assert search_maintenance_task.neural_search_bootstrap_task.run() == {"state": "healthy"}
    assert keys == [search_maintenance_task.NEURAL_BOOTSTRAP_LOCK_KEY]


def test_the_neural_bootstrap_task_does_not_probe_while_another_tick_holds_the_lock(monkeypatch):
    install_task_lock(monkeypatch, acquired=False)
    tick = MagicMock()
    monkeypatch.setattr("app.services.search.neural_bootstrap.run_bootstrap_tick", tick)

    assert search_maintenance_task.neural_search_bootstrap_task.run()["skipped"] is True
    tick.assert_not_called()


# ---------------------------------------------------------------- speaker_profile_opensearch_sync


def test_the_speaker_profile_sync_closes_its_session_and_returns_the_counts(monkeypatch):
    session = MagicMock()
    install_task_lock(monkeypatch)
    monkeypatch.setattr(speaker_profile_sync_task, "SessionLocal", lambda: session)
    monkeypatch.setattr(
        "app.services.opensearch_service.sync_speaker_profiles_to_opensearch",
        lambda db: {"updated": 3, "skipped": 1, "errors": 0} if db is session else {},
    )

    result = speaker_profile_sync_task.speaker_profile_opensearch_sync_task.run()

    assert result == {"updated": 3, "skipped": 1, "errors": 0}
    session.close.assert_called_once_with()


def test_the_speaker_profile_sync_closes_its_session_when_the_sync_fails(monkeypatch):
    session = MagicMock()
    install_task_lock(monkeypatch)
    monkeypatch.setattr(speaker_profile_sync_task, "SessionLocal", lambda: session)

    def fail(db):
        raise RuntimeError("opensearch down")

    monkeypatch.setattr("app.services.opensearch_service.sync_speaker_profiles_to_opensearch", fail)

    with pytest.raises(RuntimeError, match="opensearch down"):
        speaker_profile_sync_task.speaker_profile_opensearch_sync_task.run()

    session.close.assert_called_once_with()


def test_the_speaker_profile_sync_is_skipped_while_another_pass_holds_the_lock(monkeypatch):
    install_task_lock(monkeypatch, acquired=False)
    monkeypatch.setattr(
        speaker_profile_sync_task, "SessionLocal", MagicMock(side_effect=AssertionError)
    )

    assert speaker_profile_sync_task.speaker_profile_opensearch_sync_task.run()["skipped"] is True


# ---------------------------------------------------------------- pipeline_timing.flush_tail


def test_the_timing_tail_flush_persists_the_row_and_the_stage_records(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(postprocess, "_persist_timing_row", lambda *a: calls.append(("row", *a)))
    monkeypatch.setattr(
        postprocess, "_persist_stage_records", lambda *a: calls.append(("stages", *a))
    )

    result = postprocess.flush_pipeline_timing_tail.run("task-1", 5, 2)

    assert result == {"status": "flushed", "file_id": 5}
    assert calls == [("row", "task-1", 5, 2), ("stages", "task-1", 5)]


# ---------------------------------------------------------------- redaction.render_masked_media


@pytest.fixture
def masked(monkeypatch):
    released: list[tuple] = []
    announced: list[dict] = []
    monkeypatch.setattr(
        redaction_media_task,
        "release_download_prep_guard",
        lambda file_id, mode, fingerprint: released.append((file_id, mode, fingerprint)),
    )
    monkeypatch.setattr(
        redaction_media_task,
        "_announce",
        lambda mode, uuid, fingerprint, **kw: announced.append({"mode": mode, **kw}),
    )
    return SimpleNamespace(released=released, announced=announced)


def _render(monkeypatch, outcome):
    def render(file_id, user_id, org, revealed):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr("app.services.redaction.masked_render.render_masked_media", render)
    return redaction_media_task.render_masked_media_task.run(
        1, 2, None, [], "fp", "file-uuid", "audio"
    )


def test_a_rendered_masked_copy_is_announced_and_the_guard_released(masked, monkeypatch):
    copy = SimpleNamespace(object_key="cache/x.m4a", file_uuid="file-uuid")

    result = _render(monkeypatch, copy)

    assert result == {"status": "success", "cache_key": "cache/x.m4a"}
    assert masked.announced == [{"mode": "audio", "copy": copy}]
    assert masked.released == [(1, redaction_media_task.GUARD_MODE, "fp")]


def test_a_file_that_is_gone_is_skipped_with_an_error_event(masked, monkeypatch):
    assert _render(monkeypatch, None) == {"status": "skipped"}
    assert masked.announced == [{"mode": "audio", "error": "File not found"}]
    assert len(masked.released) == 1


def test_a_render_the_export_policy_withholds_is_reported_with_the_reason(masked, monkeypatch):
    from app.services.redaction.export_policy import ExportRedactionNotReadyError

    result = _render(monkeypatch, ExportRedactionNotReadyError("redaction not finished"))

    assert result["status"] == "error"
    assert "redaction not finished" in result["message"]
    assert len(masked.released) == 1


def test_an_unexpected_render_failure_hides_the_cause_and_still_releases_the_guard(
    masked, monkeypatch
):
    result = _render(monkeypatch, RuntimeError("secret path /srv/x"))

    assert result == {"status": "error", "message": "Failed to render the redacted media."}
    assert masked.announced == [{"mode": "audio", "error": "Failed to prepare download."}]
    assert len(masked.released) == 1


# ---------------------------------------------------------------- watch_source.*


def _source(minutes_ago, interval=15, sid=1):
    last = None if minutes_ago is None else datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return SimpleNamespace(id=sid, polling_interval_minutes=interval, last_scan_at=last)


@pytest.fixture
def scan_all_world(monkeypatch):
    install_task_lock(monkeypatch)
    sent: list[int] = []
    monkeypatch.setattr(watch_source_tasks, "session_scope", _session)
    monkeypatch.setattr(watch_source_tasks.watch_settings_service, "is_enabled", lambda db: True)
    monkeypatch.setattr(watch_source_tasks.scan_single, "delay", lambda sid: sent.append(sid))
    return sent


def test_scan_all_dispatches_only_the_sources_that_are_due(scan_all_world, monkeypatch):
    sources = [
        _source(None, sid=1),  # never scanned
        _source(20, interval=15, sid=2),  # overdue
        _source(5, interval=15, sid=3),  # not yet
        _source(1, interval=0, sid=4),  # an unset interval means the 15 minute default: not yet
    ]
    monkeypatch.setattr(watch_source_tasks, "enabled_sources", lambda db: sources)

    result = watch_source_tasks.scan_all.run()

    assert result == {"dispatched": 2, "skipped_not_due": 2}
    assert scan_all_world == [1, 2]


def test_scan_all_does_nothing_while_watching_is_disabled_or_a_pass_is_running(
    scan_all_world, monkeypatch
):
    monkeypatch.setattr(
        watch_source_tasks, "enabled_sources", MagicMock(side_effect=AssertionError)
    )
    monkeypatch.setattr(watch_source_tasks.watch_settings_service, "is_enabled", lambda db: False)

    assert watch_source_tasks.scan_all.run() == {
        "skipped": True,
        "reason": "watch sources disabled",
    }

    install_task_lock(monkeypatch, acquired=False)
    assert watch_source_tasks.scan_all.run()["reason"] == "scan_all already running"
    assert scan_all_world == []


def test_cleanup_temp_removes_only_old_watch_files(tmp_path, monkeypatch):
    monkeypatch.setattr(watch_source_tasks, "settings", SimpleNamespace(watch_temp_dir=tmp_path))
    old = time.time() - 5 * 3600
    stale = [tmp_path / "watch_a.mp4", tmp_path / "part_b.mp4", tmp_path / "stitched_c.mp4"]
    for path in stale:
        path.write_bytes(b"x")
        os.utime(path, (old, old))
    fresh = tmp_path / "watch_fresh.mp4"
    fresh.write_bytes(b"x")
    foreign = tmp_path / "other.mp4"  # not a watch temp name: never touched
    foreign.write_bytes(b"x")
    os.utime(foreign, (old, old))

    result = watch_source_tasks.cleanup_temp.run(max_age_hours=2)

    assert result == {"removed": 3}
    assert [p.exists() for p in stale] == [False, False, False]
    assert fresh.exists() and foreign.exists()


def test_cleanup_temp_with_no_temp_directory_removes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(
        watch_source_tasks, "settings", SimpleNamespace(watch_temp_dir=tmp_path / "missing")
    )

    assert watch_source_tasks.cleanup_temp.run() == {"removed": 0}
