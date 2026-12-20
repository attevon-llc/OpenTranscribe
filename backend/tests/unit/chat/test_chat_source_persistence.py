"""Which recordings an assistant answer drew on is recorded with the answer (issue #1213).

Before this, only the CITED excerpts survived a turn (``chat_message.citations``); an excerpt
offered to the model but never cited still shaped the prose and left no trace, so deleting that
recording could not reach the answer at all. These tests pin the record without a database:

* ``provenance_pairs`` turns a turn's evidence into one ``(file_uuid, cited)`` pair per file;
* ``_persist_reply`` writes those pairs for the message it just flushed, in the same session.
"""

from __future__ import annotations

import uuid as uuid_pkg
from contextlib import contextmanager
from types import SimpleNamespace
from typing import cast

import pytest

from app.services.chat import persistence
from app.services.chat.citations import provenance_pairs
from app.services.chat.turn import ChatTurn

A = str(uuid_pkg.uuid4())
B = str(uuid_pkg.uuid4())
C = str(uuid_pkg.uuid4())


def test_offered_but_not_cited_is_recorded_as_uncited():
    offered = [{"id": 1, "file_uuid": A}, {"id": 2, "file_uuid": B}]
    used = [{"id": 2, "file_uuid": B}]

    assert provenance_pairs(offered, used) == sorted([(A, False), (B, True)])


def test_a_file_offered_twice_is_cited_if_any_of_its_excerpts_was():
    offered = [{"id": 1, "file_uuid": A}, {"id": 2, "file_uuid": A}]
    used = [{"id": 2, "file_uuid": A}]

    assert provenance_pairs(offered, used) == [(A, True)]


def test_overview_files_count_as_offered_evidence():
    """A collection overview shaped the prose without a citation id of its own."""
    assert provenance_pairs([], [], extra_file_uuids=(C,)) == [(C, False)]


def test_malformed_or_missing_file_uuids_are_left_out():
    offered: list[dict] = [
        {"id": 1, "file_uuid": "not-a-uuid"},
        {"id": 2},
        {"id": 3, "file_uuid": A},
    ]

    blank = cast(tuple[str, ...], ("", None))

    assert provenance_pairs(offered, [], extra_file_uuids=blank) == [(A, False)]


def test_no_evidence_means_no_pairs():
    assert provenance_pairs([], []) == []


# --- the write path -------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _nothing_erased_meanwhile(monkeypatch):
    """The fake session runs no SQL; the erased-meanwhile check has its own DB test."""
    monkeypatch.setattr(
        persistence.message_source_queries, "sources_erased_meanwhile", lambda *a: False
    )


class _FakeSession:
    def __init__(self) -> None:
        self.added: list = []
        self.conversation = SimpleNamespace(id=5, title="t", last_message_at=None)

    def get(self, _model, _id):
        return self.conversation

    def add(self, row) -> None:
        self.added.append(row)

    def flush(self) -> None:
        for row in self.added:
            row.id = 4242


def test_the_reply_is_persisted_with_its_sources(monkeypatch):
    fake = _FakeSession()
    recorded: list[tuple] = []

    @contextmanager
    def scope():
        yield fake

    monkeypatch.setattr("app.db.session_utils.session_scope", scope)
    monkeypatch.setattr(
        persistence.message_source_queries,
        "insert_message_sources",
        lambda db, message_id, pairs: recorded.append((db, message_id, list(pairs))),
    )

    turn = ChatTurn()
    turn.answer_parts.append("Per [2].")
    turn.offered_citations = [{"id": 1, "file_uuid": A}, {"id": 2, "file_uuid": B}]
    turn.overview_file_uuids = (C,)
    used = [{"id": 2, "file_uuid": B}]
    llm = SimpleNamespace(config=SimpleNamespace(provider=SimpleNamespace(value="x"), model="m"))

    persistence._persist_reply(5, str(uuid_pkg.uuid4()), turn, used, 0, llm, False, "q")

    assert len(fake.added) == 1
    assert recorded == [(fake, 4242, sorted([(A, False), (B, True), (C, False)]))]


def test_a_turn_with_no_evidence_writes_no_source_rows(monkeypatch):
    fake = _FakeSession()
    recorded: list[tuple] = []

    @contextmanager
    def scope():
        yield fake

    monkeypatch.setattr("app.db.session_utils.session_scope", scope)
    monkeypatch.setattr(
        persistence.message_source_queries,
        "insert_message_sources",
        lambda db, message_id, pairs: recorded.append((message_id, list(pairs))),
    )
    llm = SimpleNamespace(config=SimpleNamespace(provider=SimpleNamespace(value="x"), model="m"))

    persistence._persist_reply(5, str(uuid_pkg.uuid4()), ChatTurn(), [], 0, llm, False, "q")

    assert len(fake.added) == 1
    assert recorded == []


def test_the_replayed_history_is_inherited_in_the_same_session(monkeypatch):
    """An answer that replayed an earlier answer inherits that answer's sources (issue #1213)."""
    fake = _FakeSession()
    inherited: list[tuple] = []

    @contextmanager
    def scope():
        yield fake

    monkeypatch.setattr("app.db.session_utils.session_scope", scope)
    monkeypatch.setattr(
        persistence.message_source_queries, "insert_message_sources", lambda *args: None
    )
    monkeypatch.setattr(
        persistence.message_source_queries,
        "inherit_message_sources",
        lambda db, message_id, history_ids: inherited.append((db, message_id, list(history_ids))),
    )
    turn = ChatTurn()
    turn.history_message_ids = (11, 12)
    llm = SimpleNamespace(config=SimpleNamespace(provider=SimpleNamespace(value="x"), model="m"))

    persistence._persist_reply(5, str(uuid_pkg.uuid4()), turn, [], 0, llm, False, "q")

    assert inherited == [(fake, 4242, [11, 12])]


def test_a_turn_that_replayed_nothing_inherits_nothing(monkeypatch):
    fake = _FakeSession()
    inherited: list[tuple] = []

    @contextmanager
    def scope():
        yield fake

    monkeypatch.setattr("app.db.session_utils.session_scope", scope)
    monkeypatch.setattr(
        persistence.message_source_queries,
        "inherit_message_sources",
        lambda db, message_id, history_ids: inherited.append(message_id),
    )
    llm = SimpleNamespace(config=SimpleNamespace(provider=SimpleNamespace(value="x"), model="m"))

    persistence._persist_reply(5, str(uuid_pkg.uuid4()), ChatTurn(), [], 0, llm, False, "q")

    assert inherited == []


def test_a_reply_whose_inputs_were_erased_meanwhile_is_withdrawn_by_id(monkeypatch):
    fake = _FakeSession()
    withdrawn: list[int] = []

    @contextmanager
    def scope():
        yield fake

    monkeypatch.setattr("app.db.session_utils.session_scope", scope)
    monkeypatch.setattr(
        persistence.message_source_queries, "insert_message_sources", lambda *args: None
    )
    monkeypatch.setattr(
        persistence.message_source_queries, "sources_erased_meanwhile", lambda *a: True
    )
    monkeypatch.setattr(
        persistence.message_source_queries,
        "withdraw_message",
        lambda db, message_id: withdrawn.append(message_id),
    )
    turn = ChatTurn()
    turn.offered_citations = [{"id": 1, "file_uuid": A}]
    llm = SimpleNamespace(config=SimpleNamespace(provider=SimpleNamespace(value="x"), model="m"))

    persistence._persist_reply(5, str(uuid_pkg.uuid4()), turn, [], 0, llm, False, "q")

    assert withdrawn == [4242]


def test_a_reply_dropped_because_its_source_was_erased_says_so_in_the_log(monkeypatch, caplog):
    """The FK check fails when an erasure deleted the recording first; that is not a deleted
    conversation, and the log line must not say it was."""
    from sqlalchemy.exc import IntegrityError

    constraint = "chat_message_source_media_file_id_fkey"
    orig = SimpleNamespace(diag=SimpleNamespace(constraint_name=constraint))

    class _Failing(_FakeSession):
        def flush(self) -> None:
            raise IntegrityError("INSERT", {}, cast(BaseException, orig))

    @contextmanager
    def scope():
        yield _Failing()

    monkeypatch.setattr("app.db.session_utils.session_scope", scope)
    turn = ChatTurn()
    turn.offered_citations = [{"id": 1, "file_uuid": A}]
    llm = SimpleNamespace(config=SimpleNamespace(provider=SimpleNamespace(value="x"), model="m"))

    with caplog.at_level("INFO"):
        result = persistence._persist_reply(5, str(uuid_pkg.uuid4()), turn, [], 0, llm, False, "q")

    assert result is None
    assert "recording it used was erased" in caplog.text
    assert "was deleted mid-persist" not in caplog.text
