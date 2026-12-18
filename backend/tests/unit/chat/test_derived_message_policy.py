"""What happens to an assistant answer when a recording it drew on is destroyed (issue #1213).

The owner's tiered policy, pinned here without a database:

* an ordinary delete (interactive, bulk, trash, retention, account removal) KEEPS the answer
  text and marks it ``source_deleted``;
* a GDPR erasure WITHDRAWS it (``withdrawn``: the text is emptied in the destroy's own
  transaction), and nothing can weaken that;
* a takedown HIDES it at read time only, so lifting the takedown restores it;
* a message already withdrawn is never downgraded to ``source_deleted``.

The SQL behind each action lives in ``chat/message_source_queries.py`` and is exercised by the
wave suite (``tests/api/test_chat_deleted_source_policy.py``); here the query module is replaced
by a recorder so the dispatch itself is what is tested.
"""

from __future__ import annotations

from typing import Any
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.models.chat import SOURCE_STATE_DELETED
from app.models.chat import SOURCE_STATE_WITHDRAWN
from app.services.chat import derived_message_policy as policy
from app.services.chat.derived_message_policy import DestroyTrigger

_DB = cast(Session, object())


class _Recorder:
    """Stands in for the query module: records which statement ran on which files."""

    def __init__(self, marked: int = 0, withdrawn: int = 0) -> None:
        self.calls: list[tuple[str, list[int]]] = []
        self._marked = marked
        self._withdrawn = withdrawn

    def mark_messages_for_files(self, db, file_ids):
        self.calls.append(("mark", list(file_ids)))
        return self._marked

    def withdraw_messages_for_files(self, db, file_ids):
        self.calls.append(("withdraw", list(file_ids)))
        return self._withdrawn


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder(marked=3, withdrawn=2)
    monkeypatch.setattr(policy, "queries", rec)
    return rec


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (DestroyTrigger.ORDINARY, SOURCE_STATE_DELETED),
        (DestroyTrigger.ERASURE, SOURCE_STATE_WITHDRAWN),
    ],
)
def test_each_trigger_maps_to_its_state(trigger, expected):
    assert policy.state_for(trigger) == expected


def test_an_ordinary_delete_marks_and_never_withdraws(recorder):
    result = policy.apply_on_destroy(_DB, [7, 9], trigger=DestroyTrigger.ORDINARY)

    assert recorder.calls == [("mark", [7, 9])]
    assert result == policy.DerivedMessageResult(marked=3, withdrawn=0)


def test_an_erasure_withdraws_and_never_merely_marks(recorder):
    result = policy.apply_on_destroy(_DB, [7], trigger=DestroyTrigger.ERASURE)

    assert recorder.calls == [("withdraw", [7])]
    assert result == policy.DerivedMessageResult(marked=0, withdrawn=2)


def test_the_trigger_is_keyword_only_so_a_caller_cannot_pass_it_by_position():
    with pytest.raises(TypeError):
        positional = cast(Any, policy.apply_on_destroy)
        positional(_DB, [1], DestroyTrigger.ERASURE)


def test_no_files_runs_no_statement(recorder):
    assert policy.apply_on_destroy(_DB, [], trigger=DestroyTrigger.ERASURE) == (
        policy.DerivedMessageResult()
    )
    assert recorder.calls == []


def test_an_unknown_trigger_fails_closed_to_withdraw():
    """A value nobody mapped must not fall through to the weaker action."""
    assert policy.state_for(cast(DestroyTrigger, "legal_order")) == SOURCE_STATE_WITHDRAWN


# --- read time -----------------------------------------------------------------------------


def test_a_normal_message_reads_unchanged():
    assert policy.read_view("answer", "thinking", None, hidden_by_takedown=False) == (
        "answer",
        "thinking",
        None,
    )


def test_a_marked_message_keeps_its_text_and_says_so():
    assert policy.read_view(
        "answer", "thinking", SOURCE_STATE_DELETED, hidden_by_takedown=False
    ) == ("answer", "thinking", SOURCE_STATE_DELETED)


def test_a_withdrawn_message_reads_empty_even_if_text_survived_in_the_row():
    """Defence in depth: the destroy empties the row, the read path never trusts that alone."""
    assert policy.read_view(
        "left over", "left over", SOURCE_STATE_WITHDRAWN, hidden_by_takedown=False
    ) == (
        "",
        None,
        SOURCE_STATE_WITHDRAWN,
    )


@pytest.mark.parametrize("stored_state", [None, SOURCE_STATE_DELETED])
def test_a_takedown_hides_the_text_at_read_time_whatever_the_stored_state(stored_state):
    assert policy.read_view("answer", "thinking", stored_state, hidden_by_takedown=True) == (
        "",
        None,
        SOURCE_STATE_WITHDRAWN,
    )
