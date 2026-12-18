"""Outcome audit events are durable in PostgreSQL before ``log`` returns, whatever OpenSearch does.

Every relay pass is scoped to this test's own row (``only=``): the suite may run against a stack
whose outbox holds other pending events, and those must never be delivered into a throwaway index.

Real PostgreSQL (the spool's own engine, no savepoint harness: the row must be committed and
visible to another connection) and a real OpenSearch with a throwaway index. Rows the test
wrote are deleted afterwards.

* ``log`` returns with a committed ``audit_outbox`` row and indexes nothing on the request.
* A down OpenSearch loses nothing: the row stays pending and a later relay pass indexes it
  exactly once, under its row uuid.

Run against an isolated stack, never shared data::

    POSTGRES_PORT=5876 OPENSEARCH_PORT=5880 ... \\
        pytest tests/integration/test_audit_spool_live.py -m integration -o addopts=""
"""

from __future__ import annotations

import os
import uuid as uuid_pkg
from collections.abc import Iterator

import pytest
from sqlalchemy import text

from app.auth.audit import AuditLogger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.config import settings
from app.services.audit import audit_outbox
from app.services.audit import audit_spool

pytestmark = [
    pytest.mark.integration,
    pytest.mark.xdist_group("audit_spool_live"),
    pytest.mark.skipif(
        os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true",
        reason="No OpenSearch reachable (SKIP_OPENSEARCH).",
    ),
]

MARKER = f"spool-live-{uuid_pkg.uuid4().hex[:8]}"


@pytest.fixture
def writer(monkeypatch) -> Iterator[AuditLogger]:
    from opensearchpy import OpenSearch

    from app.core.opensearch_auth import opensearch_connection_kwargs

    index = f"test_audit_spool_{uuid_pkg.uuid4().hex[:12]}"
    client = OpenSearch(**opensearch_connection_kwargs(timeout=60))
    logger = AuditLogger()
    logger.sink._ensure_index(client, index)  # the production mapping, not a copy
    monkeypatch.setattr(settings, "AUDIT_LOG_ENABLED", True)
    monkeypatch.setattr(settings, "AUDIT_LOG_TO_OPENSEARCH", True)
    monkeypatch.setattr(settings, "AUDIT_LOG_ASYNC_INDEXING", True)
    monkeypatch.setattr("app.auth.audit_sink.audit_index_name", lambda at=None: index)
    monkeypatch.setattr(logger.sink, "_get_drain_client", lambda: client)
    # The relay delivers through the module singleton it imported, not through this fixture's
    # writer: without this the writer's client (and the test's Down() stand-in) is never reached.
    monkeypatch.setattr(audit_outbox, "audit_logger", logger)
    quiet = audit_spool.Drainer(lambda: audit_outbox.RelayResult())
    monkeypatch.setattr(audit_spool, "_drainer", quiet)
    logger.async_recorder = audit_spool.spool_event
    try:
        yield logger
    finally:
        with audit_spool.spool_engine().begin() as conn:
            conn.execute(
                text("DELETE FROM audit_outbox WHERE payload->>'username' = :m"), {"m": MARKER}
            )
        quiet.close()
        client.indices.delete(index=index, ignore=[404], request_timeout=60)


def _rows() -> list:
    with audit_spool.spool_engine().connect() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT event_uuid::text AS u, status FROM audit_outbox "
                    "WHERE payload->>'username' = :m"
                ),
                {"m": MARKER},
            )
        )


def _mine() -> list[str]:
    """The uuids of this test's own rows: the only rows any relay pass here may touch."""
    return [r.u for r in _rows()]


def _log(writer: AuditLogger) -> None:
    writer.log(AuditEventType.AUTH_LOGOUT, AuditOutcome.SUCCESS, user_id=1, username=MARKER)


def test_log_returns_with_a_committed_row_and_no_request_side_index_write(writer):
    client = writer.sink._get_drain_client()

    _log(writer)

    assert [r.status for r in _rows()] == ["pending"]
    client.indices.refresh(index="test_audit_spool_*")
    hits = client.search(index="test_audit_spool_*", body={"query": {"term": {"username": MARKER}}})
    assert hits["hits"]["hits"] == [], "nothing was indexed on the request thread"


def test_a_down_opensearch_loses_nothing_and_the_relay_indexes_it_once(writer, monkeypatch):
    class Down:
        def __getattr__(self, name):
            raise ConnectionError("opensearch is down")

    real_client = writer.sink._get_drain_client()
    monkeypatch.setattr(writer.sink, "_get_drain_client", lambda: Down())
    _log(writer)
    mine = _mine()
    outcome = audit_outbox.relay(only=mine, session_factory=audit_spool.spool_session)
    assert outcome.retrying >= 1 and [r.status for r in _rows()] == ["pending"]

    monkeypatch.setattr(writer.sink, "_get_drain_client", lambda: real_client)
    with audit_spool.spool_engine().begin() as conn:
        conn.execute(
            text("UPDATE audit_outbox SET next_attempt_at = now() WHERE payload->>'username' = :m"),
            {"m": MARKER},
        )
    audit_outbox.relay(only=mine, session_factory=audit_spool.spool_session)
    resent = audit_outbox.relay(only=mine, session_factory=audit_spool.spool_session)
    assert resent.claimed == 0, "a sent row is not claimed again"

    (row,) = _rows()
    assert row.status == "sent"
    real_client.indices.refresh(index="test_audit_spool_*")
    hits = real_client.search(
        index="test_audit_spool_*", body={"query": {"term": {"username": MARKER}}}
    )
    assert [h["_id"] for h in hits["hits"]["hits"]] == [row.u]
