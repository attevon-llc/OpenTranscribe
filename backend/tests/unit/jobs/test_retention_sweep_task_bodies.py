"""The daily retention and lifecycle beat tasks, called through their task objects.

The logic of each sweep is tested in its own module; pinned here is each task's own work: the
overlap-lock skip, the session it hands the logic, what it returns and what it audits.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.tasks.accounts import account_lifecycle
from app.tasks.accounts import legal_retention
from app.tasks.privacy import privacy_retention
from app.tasks.privacy import voiceprint_retention
from app.tasks.trash import trash
from tests.unit.support._fake_task_lock import install_task_lock

pytestmark = pytest.mark.unit

DB = object()


@contextmanager
def _session():
    yield DB


def test_the_inactivity_sweep_runs_one_pass_under_its_lock(monkeypatch):
    keys = install_task_lock(monkeypatch)
    monkeypatch.setattr(account_lifecycle, "session_scope", _session)
    passes: list[object] = []

    def run_inactivity_sweep(db):
        passes.append(db)
        return {"deactivated": 2}

    monkeypatch.setattr(
        account_lifecycle.account_lifecycle_service, "run_inactivity_sweep", run_inactivity_sweep
    )

    assert account_lifecycle.run_account_inactivity_sweep.run() == {"deactivated": 2}
    assert passes == [DB]
    assert keys == [account_lifecycle.ACCOUNT_INACTIVITY_LOCK_KEY]


def test_an_overlapping_inactivity_sweep_is_skipped_without_touching_the_database(monkeypatch):
    install_task_lock(monkeypatch, acquired=False)
    monkeypatch.setattr(account_lifecycle, "session_scope", MagicMock(side_effect=AssertionError))
    service = MagicMock()
    monkeypatch.setattr(
        account_lifecycle.account_lifecycle_service, "run_inactivity_sweep", service
    )

    result = account_lifecycle.run_account_inactivity_sweep.run()

    assert result["status"] == "skipped"
    service.assert_not_called()


def test_legal_retention_audits_a_deletion_and_flags_a_full_tick(monkeypatch):
    audited: list[dict] = []
    monkeypatch.setattr("app.db.session_utils.session_scope", _session)
    monkeypatch.setattr(
        legal_retention,
        "delete_due_acceptances",
        lambda db, limit: legal_retention.MAX_DELETIONS_PER_RUN if db is DB else 0,
    )
    monkeypatch.setattr(
        "app.auth.audit.audit_logger.log", lambda **kwargs: audited.append(kwargs["details"])
    )

    result = legal_retention.legal_acceptance_retention_sweep.run()

    assert result == {
        "status": "ok",
        "deleted": legal_retention.MAX_DELETIONS_PER_RUN,
        "truncated": True,
    }
    assert audited == [{"records_deleted": legal_retention.MAX_DELETIONS_PER_RUN}]


def test_legal_retention_with_nothing_due_writes_no_audit_event(monkeypatch):
    audited: list[dict] = []
    monkeypatch.setattr("app.db.session_utils.session_scope", _session)
    monkeypatch.setattr(legal_retention, "delete_due_acceptances", lambda db, limit: 0)
    monkeypatch.setattr("app.auth.audit.audit_logger.log", lambda **kw: audited.append(kw))

    assert legal_retention.legal_acceptance_retention_sweep.run() == {
        "status": "ok",
        "deleted": 0,
        "truncated": False,
    }
    assert audited == []


def test_privacy_retention_runs_the_steps_with_the_current_time(monkeypatch):
    seen: list[tuple[object, datetime]] = []

    def run_sweep(factory, now):
        seen.append((factory, now))
        return {"chat": {"deleted": 3}}

    monkeypatch.setattr(privacy_retention.retention_steps, "run_sweep", run_sweep)

    assert privacy_retention.privacy_retention_sweep.run() == {"chat": {"deleted": 3}}
    [(factory, now)] = seen
    assert factory is privacy_retention.SessionLocal
    assert now.tzinfo is not None


def test_voiceprint_retention_hands_the_sweep_a_session(monkeypatch):
    monkeypatch.setattr("app.db.session_utils.session_scope", _session)
    monkeypatch.setattr(
        voiceprint_retention, "run_sweep", lambda db: {"status": "ok", "same_db": db is DB}
    )

    assert voiceprint_retention.voiceprint_retention_sweep.run() == {
        "status": "ok",
        "same_db": True,
    }


def test_purge_now_limits_the_purge_to_the_files_it_was_given(monkeypatch):
    calls: list[dict] = []

    def purge_due(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(as_dict=lambda: {"purged": len(kwargs["file_ids"])})

    monkeypatch.setattr("app.services.trash.trash_purge.purge_due", purge_due)

    assert trash.purge_trash_now.run([4, 5, 6]) == {"purged": 3}
    assert calls == [{"file_ids": [4, 5, 6], "limit": 3}]
    assert trash.purge_trash_now.run([]) == {"purged": 0}
    assert calls[1]["limit"] == 1, "an empty list still asks for a positive limit"
