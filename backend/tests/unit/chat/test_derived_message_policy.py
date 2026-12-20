"""What happens to an assistant answer when a recording it drew on is destroyed (issue #1213).

The owner's tiered policy, pinned here without a database:

* an ordinary delete (interactive, bulk, trash, retention, account removal) KEEPS the answer
  text and marks it ``source_deleted``;
* a GDPR erasure WITHDRAWS it (``withdrawn``: the text is emptied in the destroy's own
  transaction), and nothing can weaken that;
* a takedown HIDES it at read time only, so lifting the takedown restores it;
* a message already withdrawn is never downgraded to ``source_deleted``;
* only the erasure tier also strips the recording from the scopes and bumps the retrieval cache,
  and the speaker names an answer resolved leave with the answer.

The SQL behind each action lives in ``chat/message_source_queries.py`` and is exercised by the
wave suite (``tests/api/test_chat_deleted_source_policy.py``); here the query module is replaced
by a recorder so the dispatch itself is what is tested.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest
from sqlalchemy.orm import Session

from app.models.chat import SOURCE_STATE_DELETED
from app.models.chat import SOURCE_STATE_WITHDRAWN
from app.services.chat import derived_message_policy as policy
from app.services.chat import retrieval_cache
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

    def strip_scope_files(self, db, file_uuids):
        self.calls.append(("strip", list(file_uuids)))


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder(marked=3, withdrawn=2)
    monkeypatch.setattr(policy, "queries", rec)
    return rec


@pytest.fixture
def cache_bumps(monkeypatch):
    bumps: list[int] = []
    monkeypatch.setattr(retrieval_cache, "bump_corpus_version", lambda: bumps.append(1))
    return bumps


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (DestroyTrigger.ORDINARY, SOURCE_STATE_DELETED),
        (DestroyTrigger.ERASURE, SOURCE_STATE_WITHDRAWN),
        (DestroyTrigger.LEGAL_REMOVAL, SOURCE_STATE_WITHDRAWN),
    ],
)
def test_each_trigger_maps_to_its_state(trigger, expected):
    assert policy.state_for(trigger) == expected


def test_an_ordinary_delete_marks_and_never_withdraws(recorder):
    result = policy.apply_on_destroy(_DB, [7, 9], trigger=DestroyTrigger.ORDINARY)

    assert recorder.calls == [("mark", [7, 9])]
    assert result == policy.DerivedMessageResult(marked=3, withdrawn=0)


def test_an_erasure_withdraws_and_never_merely_marks(recorder, cache_bumps):
    result = policy.apply_on_destroy(_DB, [7], trigger=DestroyTrigger.ERASURE, file_uuids=["u-7"])

    assert recorder.calls == [("withdraw", [7]), ("strip", ["u-7"])]
    assert result == policy.DerivedMessageResult(marked=0, withdrawn=2)


def test_an_ordinary_delete_leaves_the_scopes_and_the_cache_alone(recorder, cache_bumps):
    policy.apply_on_destroy(_DB, [7], trigger=DestroyTrigger.ORDINARY, file_uuids=["u-7"])

    assert [name for name, _ in recorder.calls] == ["mark"]
    assert cache_bumps == []


def test_a_legal_removal_withdraws_strips_the_scopes_and_bumps_the_cache(recorder, cache_bumps):
    """The takedown's removal is the legal tier too: it must reach exactly what an erasure does."""
    result = policy.apply_on_destroy(
        _DB, [7], trigger=DestroyTrigger.LEGAL_REMOVAL, file_uuids=["u-7"]
    )

    assert recorder.calls == [("withdraw", [7]), ("strip", ["u-7"])]
    assert result == policy.DerivedMessageResult(marked=0, withdrawn=2)
    assert cache_bumps == [1]


def test_a_legal_removal_that_names_no_uuid_is_refused_never_half_applied(recorder, cache_bumps):
    with pytest.raises(ValueError, match="file_uuids"):
        policy.apply_on_destroy(_DB, [7], trigger=DestroyTrigger.LEGAL_REMOVAL)

    assert recorder.calls == []


def test_an_erasure_bumps_the_retrieval_cache_once(recorder, cache_bumps):
    policy.apply_on_destroy(_DB, [7, 9], trigger=DestroyTrigger.ERASURE, file_uuids=["a", "b"])

    assert cache_bumps == [1]


def test_an_erasure_that_names_no_uuid_is_refused_never_half_applied(recorder, cache_bumps):
    """The scopes are found by uuid: without one the legal tier would silently skip them."""
    with pytest.raises(ValueError, match="file_uuids"):
        policy.apply_on_destroy(_DB, [7], trigger=DestroyTrigger.ERASURE)

    assert recorder.calls == []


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

RESOLVED = {
    "speaker_resolution": {"matched": ["Dana"]},
    "rewritten_query": "what did Dana say",
    "plan": {"steps": ["speaker:Dana"]},
    "files_searched": 2,
}


def test_a_normal_message_reads_unchanged():
    assert policy.read_view("answer", "thinking", None, RESOLVED, hidden_by_takedown=False) == (
        "answer",
        "thinking",
        None,
        RESOLVED,
    )


def test_a_marked_message_keeps_its_text_and_says_so():
    assert policy.read_view(
        "answer", "thinking", SOURCE_STATE_DELETED, RESOLVED, hidden_by_takedown=False
    ) == ("answer", "thinking", SOURCE_STATE_DELETED, RESOLVED)


def test_a_withdrawn_message_reads_empty_even_if_text_survived_in_the_row():
    """Defence in depth: the destroy empties the row, the read path never trusts that alone."""
    assert policy.read_view(
        "left over", "left over", SOURCE_STATE_WITHDRAWN, RESOLVED, hidden_by_takedown=False
    ) == ("", None, SOURCE_STATE_WITHDRAWN, {"files_searched": 2})


@pytest.mark.parametrize("stored_state", [None, SOURCE_STATE_DELETED])
def test_a_takedown_hides_the_text_at_read_time_whatever_the_stored_state(
    stored_state,
):
    assert policy.read_view(
        "answer", "thinking", stored_state, RESOLVED, hidden_by_takedown=True
    ) == ("", None, SOURCE_STATE_WITHDRAWN, {"files_searched": 2})


def test_hiding_never_mutates_the_stored_metadata():
    stored = {"speaker_resolution": {"matched": ["Dana"]}}

    policy.read_view("a", None, SOURCE_STATE_WITHDRAWN, stored, hidden_by_takedown=False)

    assert stored == {"speaker_resolution": {"matched": ["Dana"]}}


def test_metadata_with_nothing_else_reads_as_none_when_hidden():
    assert (
        policy.read_view(
            "a", None, SOURCE_STATE_WITHDRAWN, {"speaker_resolution": {}}, hidden_by_takedown=False
        )[3]
        == {}
    )
    assert (
        policy.read_view("a", None, SOURCE_STATE_WITHDRAWN, None, hidden_by_takedown=False)[3]
        is None
    )


# --- what is replayed to the model ----------------------------------------------------------


def _row(row_id: int, state: str | None, content: str = "text", role: str = "assistant"):
    return SimpleNamespace(id=row_id, source_state=state, content=content, role=role)


def test_history_view_drops_withdrawn_hidden_and_empty_answers_only():
    rows = [
        _row(1, None),
        _row(2, SOURCE_STATE_WITHDRAWN),
        _row(3, SOURCE_STATE_DELETED),
        _row(4, None),
        _row(5, None, content=""),
    ]

    kept = policy.history_view(rows, hidden_ids={4})

    assert [r.id for r in kept] == [1, 3]


def test_history_view_drops_the_question_of_a_dropped_answer():
    rows = [
        _row(1, None, role="user"),
        _row(2, SOURCE_STATE_WITHDRAWN),
        _row(3, None, role="user"),
        _row(4, None),
        _row(5, None, role="user"),
        _row(6, None),
    ]

    kept = policy.history_view(rows, hidden_ids={6})

    assert [r.id for r in kept] == [3, 4]


def test_history_view_never_leaves_two_turns_of_one_role_in_a_row():
    rows = [
        _row(1, None, role="user"),
        _row(2, None, content=""),  # answer lost before it streamed
        _row(3, None, role="user"),
        _row(4, None),
    ]

    kept = policy.history_view(rows, hidden_ids=set())

    assert [(r.id, r.role) for r in kept] == [(3, "user"), (4, "assistant")]
