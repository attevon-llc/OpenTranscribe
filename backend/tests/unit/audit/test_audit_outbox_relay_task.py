"""The relay task: pending rows go out once, a retrying pass stops the run, a rerun sends nothing new."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core.constants.audit import AUDIT_OUTBOX_BATCH_SIZE
from app.services.audit import audit_outbox
from app.services.audit.audit_outbox import RelayResult
from app.tasks.audit.audit_outbox_relay import audit_outbox_relay


@pytest.fixture
def relay(monkeypatch):
    """Drive the task with a scripted sequence of relay passes."""
    state = SimpleNamespace(passes=[], calls=0, pruned=0, stuck=0)

    @contextmanager
    def fake_scope():
        yield object()

    def one_pass(*_a, **_k):
        state.calls += 1
        return state.passes.pop(0) if state.passes else RelayResult()

    monkeypatch.setattr("app.db.session_utils.session_scope", fake_scope)
    monkeypatch.setattr(audit_outbox, "relay", one_pass)
    monkeypatch.setattr(audit_outbox, "prune_sent", lambda _db: state.pruned)
    monkeypatch.setattr(audit_outbox, "update_stuck_gauge", lambda: state.stuck)
    return state


def test_a_short_pass_delivers_and_ends_the_run(relay):
    relay.passes = [RelayResult(claimed=3, sent=2, already_in_sink=1)]

    result = audit_outbox_relay.run()

    assert relay.calls == 1
    assert (result["sent"], result["already_in_sink"], result["retrying"]) == (2, 1, 0)


def test_full_passes_continue_until_a_short_one(relay):
    full = RelayResult(claimed=AUDIT_OUTBOX_BATCH_SIZE, sent=AUDIT_OUTBOX_BATCH_SIZE)
    relay.passes = [full, full, RelayResult(claimed=1, sent=1)]

    result = audit_outbox_relay.run()

    assert relay.calls == 3
    assert result["sent"] == 2 * AUDIT_OUTBOX_BATCH_SIZE + 1


def test_a_retrying_row_stops_the_run_and_is_left_for_the_next_one(relay):
    relay.passes = [
        RelayResult(claimed=AUDIT_OUTBOX_BATCH_SIZE, sent=AUDIT_OUTBOX_BATCH_SIZE - 1, retrying=1),
        RelayResult(claimed=AUDIT_OUTBOX_BATCH_SIZE, sent=AUDIT_OUTBOX_BATCH_SIZE),
    ]

    result = audit_outbox_relay.run()

    assert relay.calls == 1, "a backing-off row must not be hammered within one run"
    assert result["retrying"] == 1


def test_a_rerun_with_nothing_pending_sends_nothing_again(relay):
    relay.passes = [RelayResult(claimed=2, sent=2)]
    first = audit_outbox_relay.run()
    second = audit_outbox_relay.run()

    assert first["sent"] == 2
    assert second["sent"] == 0 and second["retrying"] == 0


def test_stuck_rows_are_logged_at_error_and_reported(relay, caplog):
    relay.stuck = 4
    relay.pruned = 2

    with caplog.at_level(logging.ERROR):
        result = audit_outbox_relay.run()

    assert (result["stuck"], result["pruned"]) == (4, 2)
    assert any(
        r.levelno == logging.ERROR and "4 governance audit" in r.getMessage()
        for r in caplog.records
    )
