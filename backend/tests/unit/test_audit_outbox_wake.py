"""``audit_outbox.deliver`` after a commit does no sink work on the request thread.

When the API has installed the spool, ``deliver`` wakes the drainer; the inline relay (a bulk
request on the 10 s drain client) remains only for a process with no drainer. DB-free: the
relay and the hook are stand-ins.
"""

from __future__ import annotations

import pytest

from app.auth.audit import audit_logger
from app.core.config import settings
from app.services.audit import audit_outbox
from app.services.audit import audit_spool


@pytest.fixture
def relay_calls(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(audit_outbox, "relay", lambda only=None, **kw: calls.append(list(only)))
    return calls


def test_with_a_wake_hook_deliver_wakes_and_makes_no_sink_call(monkeypatch, relay_calls):
    woken: list[int] = []
    monkeypatch.setattr(audit_outbox, "after_commit_wake", lambda: woken.append(1))

    audit_outbox.deliver(["a", "b"])

    assert woken == [1]
    assert relay_calls == [], "no OpenSearch work on the committing thread"


def test_without_a_hook_deliver_relays_inline_as_before(monkeypatch, relay_calls):
    monkeypatch.setattr(audit_outbox, "after_commit_wake", None)

    audit_outbox.deliver(["a", "b"])

    assert relay_calls == [["a", "b"]]


def test_nothing_staged_wakes_nothing(monkeypatch, relay_calls):
    woken: list[int] = []
    monkeypatch.setattr(audit_outbox, "after_commit_wake", lambda: woken.append(1))

    audit_outbox.deliver([])

    assert woken == [] and relay_calls == []


def test_installing_the_spool_sets_the_hook(monkeypatch):
    monkeypatch.setattr(audit_outbox, "after_commit_wake", None)
    monkeypatch.setattr(settings, "AUDIT_LOG_ASYNC_INDEXING", True)

    audit_spool.install()

    assert audit_outbox.after_commit_wake == audit_spool._drainer.wake


def test_installing_the_spool_with_async_indexing_off_changes_nothing(monkeypatch):
    monkeypatch.setattr(audit_outbox, "after_commit_wake", None)
    monkeypatch.setattr(settings, "AUDIT_LOG_ASYNC_INDEXING", False)
    monkeypatch.setattr(audit_logger, "async_recorder", None)

    audit_spool.install()

    assert audit_outbox.after_commit_wake is None and audit_logger.async_recorder is None
