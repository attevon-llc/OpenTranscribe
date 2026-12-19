"""``AuditLogger.log`` records an outcome event in the audit outbox, not in OpenSearch.

Pure unit tests (no database, no OpenSearch): the spool and the synchronous writer are
stand-ins. What is pinned: the request thread never indexes when the spool took the event;
the event document is the one the old path indexed; a failed spool degrades to the old path
(the event is still indexed or in the fallback file); each switch (indexing off, async off)
bypasses the spool.
"""

from __future__ import annotations

import logging

import pytest

from app.auth.audit import AuditLogger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.config import settings
from app.services.audit import audit_outbox
from app.services.audit import audit_spool


@pytest.fixture
def writer(monkeypatch) -> AuditLogger:
    monkeypatch.setattr(settings, "AUDIT_LOG_ENABLED", True)
    monkeypatch.setattr(settings, "AUDIT_LOG_TO_OPENSEARCH", True)
    monkeypatch.setattr(settings, "AUDIT_LOG_ASYNC_INDEXING", True)
    return AuditLogger()


@pytest.fixture
def seen(monkeypatch, writer) -> dict[str, list]:
    """What the spool took and what the request thread indexed."""
    calls: dict[str, list] = {"spooled": [], "indexed": []}

    def take(event: dict) -> bool:
        calls["spooled"].append(event)
        return True

    def index(event: dict) -> None:
        calls["indexed"].append(event)

    writer.async_recorder = take
    monkeypatch.setattr(writer.sink, "_index_to_opensearch", index)
    return calls


def _log(writer: AuditLogger) -> None:
    writer.log(
        AuditEventType.AUTH_LOGOUT,
        AuditOutcome.SUCCESS,
        user_id=7,
        username="a@example.com",
        source_ip="10.0.0.5",
        details={"all_sessions": False},
    )


def test_a_spooled_event_is_not_indexed_on_the_request_thread(writer, seen):
    _log(writer)

    assert len(seen["spooled"]) == 1
    assert seen["indexed"] == []


def test_the_spooled_document_is_the_one_the_old_path_indexed(writer, seen):
    _log(writer)

    event = seen["spooled"][0]
    assert event["event_type"] == "auth.logout" and event["outcome"] == "success"
    assert event["user_id"] == 7 and event["source_ip"] == "10.0.0.5"
    assert event["details"] == {"all_sessions": False}
    assert set(event) == {
        "timestamp",
        "request_id",
        "event_type",
        "outcome",
        "user_id",
        "organization_id",
        "username",
        "source_ip",
        "user_agent",
        "error_code",
        "details",
    }


def test_the_audit_line_is_written_when_the_event_is_spooled(writer, seen, caplog):
    with caplog.at_level(logging.INFO, logger="audit"):
        _log(writer)

    lines = [r.getMessage() for r in caplog.records if r.name == "audit"]
    assert len(lines) == 1 and '"event_type": "auth.logout"' in lines[0]


def test_a_failed_spool_falls_back_to_indexing_the_event_now(monkeypatch, writer, seen):
    writer.async_recorder = lambda event: False

    _log(writer)

    assert len(seen["indexed"]) == 1, "the event must not be lost when the outbox is down"


def test_async_indexing_off_indexes_on_the_request_and_never_spools(monkeypatch, writer, seen):
    monkeypatch.setattr(settings, "AUDIT_LOG_ASYNC_INDEXING", False)

    _log(writer)

    assert seen["spooled"] == [] and len(seen["indexed"]) == 1


def test_with_opensearch_off_nothing_is_spooled_or_indexed(monkeypatch, writer, seen):
    monkeypatch.setattr(settings, "AUDIT_LOG_TO_OPENSEARCH", False)

    _log(writer)

    assert seen["spooled"] == [] and seen["indexed"] == []


def test_without_an_installed_recorder_log_indexes_synchronously(writer, seen):
    writer.async_recorder = None

    _log(writer)

    assert len(seen["indexed"]) == 1


def test_install_wires_the_spool_into_the_process_wide_logger(monkeypatch):
    from app.auth.audit import audit_logger

    monkeypatch.setattr(audit_logger, "async_recorder", None)
    monkeypatch.setattr(settings, "AUDIT_LOG_ASYNC_INDEXING", True)

    audit_spool.install()

    assert audit_logger.async_recorder is audit_spool.spool_event


def test_starting_the_api_installs_the_spool(monkeypatch):
    """The API's lifespan is what sets the recorder: a process that never does it silently
    goes back to indexing on the request thread."""
    from fastapi.testclient import TestClient

    from app.auth.audit import audit_logger
    from app.main import app

    monkeypatch.setattr(audit_logger, "async_recorder", None)
    monkeypatch.setattr(settings, "AUDIT_LOG_ASYNC_INDEXING", True)
    monkeypatch.setattr(audit_outbox, "after_commit_wake", None)

    with TestClient(app):
        assert audit_logger.async_recorder is audit_spool.spool_event


def test_a_celery_worker_does_not_install_the_spool(monkeypatch):
    """Workers index synchronously: a spool pool per prefork child would overrun PostgreSQL's
    connection budget (test_db_connection_budget)."""
    import importlib

    import app.tasks.audit.audit_outbox_relay as relay_task
    from app.auth.audit import audit_logger

    monkeypatch.setattr(audit_logger, "async_recorder", None)

    importlib.reload(relay_task)

    assert audit_logger.async_recorder is None
