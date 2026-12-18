"""``AuditLogger.deliver_many``: one bulk request delivers a batch of outbox events.

Pure unit tests against an in-memory bulk endpoint (no database): per-item outcomes (created,
already in the index, refused, retryable), a down sink, the month an event belongs to, and the
audit line, which is written once per event and never for an event the caller already wrote.
"""

from __future__ import annotations

import logging

import pytest
from opensearchpy.exceptions import ConnectionError as OsConnectionError

from app.auth.audit import AuditLogger
from app.auth.audit_sink import AuditSink
from app.auth.audit_sink import AuditSinkUnavailableError
from app.core.config import settings
from tests.unit.support.audit_bulk_fakes import FakeBulkOpenSearch


@pytest.fixture
def sink(monkeypatch) -> FakeBulkOpenSearch:
    fake = FakeBulkOpenSearch()
    monkeypatch.setattr(settings, "AUDIT_LOG_TO_OPENSEARCH", True)
    monkeypatch.setattr(AuditSink, "_get_drain_client", lambda self: fake)
    return fake


@pytest.fixture
def writer() -> AuditLogger:
    return AuditLogger()


def _event(n: int, when: str = "2026-11-05T10:00:00+00:00") -> dict:
    return {"timestamp": when, "event_type": "auth.logout", "outcome": "success", "user_id": n}


def test_a_batch_is_one_bulk_request_and_each_event_lands_under_its_uuid(sink, writer):
    items = [(f"id-{n}", _event(n)) for n in range(5)]

    outcomes = writer.deliver_many(items)

    assert sink.bulk_calls == 1
    assert {o.outcome for o in outcomes.values()} == {"sent"}
    assert {doc_id for _, doc_id in sink.docs} == {f"id-{n}" for n in range(5)}


def test_an_event_goes_to_the_month_of_its_own_timestamp(sink, writer):
    writer.deliver_many([("a", _event(1, "2025-01-31T23:59:59+00:00")), ("b", _event(2))])

    assert set(sink.docs) == {("audit-logs-2025.01", "a"), ("audit-logs-2026.11", "b")}


def test_a_resend_is_already_in_the_sink_and_adds_nothing(sink, writer):
    writer.deliver_many([("a", _event(1))])

    outcomes = writer.deliver_many([("a", _event(1)), ("b", _event(2))])

    assert outcomes["a"].outcome == "exists"
    assert outcomes["b"].outcome == "sent"
    assert len(sink.docs) == 2


def test_a_refused_document_is_rejected_and_the_rest_still_land(sink, writer):
    sink.item_status["bad"] = 400

    outcomes = writer.deliver_many([("ok", _event(1)), ("bad", _event(2))])

    assert outcomes["bad"].outcome == "rejected" and outcomes["bad"].error
    assert outcomes["ok"].outcome == "sent"
    assert ("audit-logs-2026.11", "bad") not in sink.docs


@pytest.mark.parametrize("status", [429, 502, 503])
def test_a_busy_sink_answer_for_one_event_means_retry_that_event(sink, writer, status):
    sink.item_status["slow"] = status

    outcomes = writer.deliver_many([("ok", _event(1)), ("slow", _event(2))])

    assert outcomes["slow"].outcome == "retry"
    assert outcomes["ok"].outcome == "sent"


def test_a_sink_that_is_down_fails_the_whole_call(sink, writer):
    sink.failure = OsConnectionError("N/A", "connection refused", Exception("down"))

    with pytest.raises(AuditSinkUnavailableError):
        writer.deliver_many([("a", _event(1))])


def test_the_line_is_written_once_per_sent_event_and_not_for_a_resend(sink, writer, caplog):
    with caplog.at_level(logging.INFO, logger="audit"):
        writer.deliver_many([("a", _event(1))])
        writer.deliver_many([("a", _event(1))])

    assert len([r for r in caplog.records if r.name == "audit"]) == 1


def test_an_event_whose_line_was_already_written_is_not_written_again(sink, writer, caplog):
    with caplog.at_level(logging.INFO, logger="audit"):
        writer.deliver_many([("a", _event(1)), ("b", _event(2))], line_written={"a"})

    lines = [r.getMessage() for r in caplog.records if r.name == "audit"]
    assert len(lines) == 1 and '"user_id": 2' in lines[0], "only the event whose line is not out"
    assert set(sink.docs) == {("audit-logs-2026.11", "a"), ("audit-logs-2026.11", "b")}


def test_with_indexing_off_everything_counts_as_sent_and_only_the_line_is_written(
    monkeypatch, writer, caplog
):
    monkeypatch.setattr(settings, "AUDIT_LOG_TO_OPENSEARCH", False)

    with caplog.at_level(logging.INFO, logger="audit"):
        outcomes = writer.deliver_many([("a", _event(1))])

    assert outcomes["a"].outcome == "sent"
    assert len([r for r in caplog.records if r.name == "audit"]) == 1
