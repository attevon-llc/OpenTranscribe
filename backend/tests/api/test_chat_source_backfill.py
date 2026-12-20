"""The one-off that gives answers written before #1213 the sources they replayed (issue #1213).

Real Postgres. Answers persisted before ``inherit_message_sources`` existed link only to the
recordings they drew on themselves, so erasing a recording did not reach a later answer that
only built on the earlier one. The backfill (``services/chat/source_backfill``, run by the Celery
task ``tasks/chat/source_backfill``) adds those links in keyset batches, withdraws the later
answers of a conversation where an erasure already happened, and cuts the metadata of withdrawn
answers down to the count and timing keys. It is idempotent, and a re-run changes nothing.

Never run against live data by these tests: they seed their own rows inside the test savepoint.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fixtures.chat_derived_rows import ANSWER
from fixtures.chat_derived_rows import answer_in
from fixtures.chat_derived_rows import conversation
from fixtures.chat_derived_rows import media_file
from fixtures.chat_derived_rows import message_row
from fixtures.chat_derived_rows import silence_external_stores
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import OperationalError

from app.services.chat import source_backfill
from app.services.privacy import gdpr_erasure_steps
from app.tasks.chat import source_backfill as backfill_task

pytestmark = pytest.mark.xdist_group("chat_source_backfill")

TEXT_METADATA = {
    "speaker_resolution": {"matched": ["Dana Whitfield"]},
    "rewritten_query": "what did Dana Whitfield say",
    "aggregation": {"count": 1, "coverage": {"speaker_not_found": "Zara", "tied_at_top": 2}},
    "files_searched": 2,
}
KEPT_METADATA = {"aggregation": {"count": 1, "coverage": {"tied_at_top": 2}}, "files_searched": 2}


@pytest.fixture
def quiet_stores(monkeypatch):
    silence_external_stores(monkeypatch)


def _erase(db_session, *files) -> None:
    summary: dict[str, Any] = {"legal_holds_skipped": 0, "errors": [], "media_files_deleted": 0}
    gdpr_erasure_steps._purge_files(db_session, list(files), summary)
    assert summary["media_files_deleted"] == len(files), summary


def _run_all(db_session, *, batch_size: int = 500) -> list[source_backfill.BatchResult]:
    """Run the batches to the end, as the task chain does."""
    results: list[source_backfill.BatchResult] = []
    after = 0
    while True:
        result = source_backfill.run_batch(db_session, after, batch_size)
        db_session.commit()
        results.append(result)
        after = result.last_id
        if not result.has_more:
            return results


def _source_rows(db_session) -> list[tuple[int, int | None, bool]]:
    return [
        (int(r[0]), r[1], bool(r[2]))
        for r in db_session.execute(
            text("SELECT message_id, media_file_id, cited FROM chat_message_source ORDER BY id")
        )
    ]


def _chain(db_session, owner, gone, other):
    """One conversation: an answer on ``gone``, then two that only replayed it (no own link)."""
    conv = conversation(db_session, owner)
    first = answer_in(db_session, conv, [(gone, True)])
    second = answer_in(db_session, conv, [(other, False)])
    third = answer_in(db_session, conv, [])
    return conv, first, second, third


def test_without_the_backfill_an_erasure_misses_the_answers_that_replayed_the_first(
    normal_user, db_session, quiet_stores
):
    """The control: this is the gap the backfill closes, so the next test is not vacuous."""
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    _, first, second, third = _chain(db_session, normal_user, gone, other)

    _erase(db_session, gone)

    assert message_row(db_session, first).source_state == "withdrawn"
    assert message_row(db_session, third).content == ANSWER


def test_after_the_backfill_an_erasure_withdraws_the_answers_that_replayed_the_first(
    normal_user, db_session, quiet_stores
):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    conv, first, second, third = _chain(db_session, normal_user, gone, other)
    earlier = answer_in(db_session, conversation(db_session, normal_user), [(other, True)])

    _run_all(db_session)
    _erase(db_session, gone)

    for message_id in (first, second, third):
        row = message_row(db_session, message_id)
        assert (row.content, row.source_state) == ("", "withdrawn"), message_id
    # Another conversation's answer on a recording that was not erased is not reached.
    assert message_row(db_session, earlier).content == ANSWER


def test_an_answer_does_not_inherit_from_a_later_one(normal_user, db_session):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    early = answer_in(db_session, conv, [(other, True)])
    late = answer_in(db_session, conv, [(gone, True)])

    _run_all(db_session)

    linked = {
        (int(r[0]), int(r[1]))
        for r in db_session.execute(
            text("SELECT message_id, media_file_id FROM chat_message_source")
        )
    }
    assert (early, gone.id) not in linked
    assert (late, other.id) in linked


def test_a_second_run_changes_nothing(normal_user, db_session):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    _chain(db_session, normal_user, gone, other)
    first_run = _run_all(db_session)
    assert sum(r.inherited for r in first_run) > 0
    before = _source_rows(db_session)

    second_run = _run_all(db_session)

    assert _source_rows(db_session) == before
    assert [(r.inherited, r.withdrawn, r.stripped) for r in second_run] == [(0, 0, 0)] * len(
        second_run
    )


def test_a_conversation_where_an_erasure_already_happened_loses_its_later_answers(
    normal_user, db_session
):
    """The earlier answer's source link is gone (NULL) so only its ``withdrawn`` state remains."""
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    before = answer_in(db_session, conv, [(other, True)])
    erased = answer_in(db_session, conv, [(gone, True)], metadata=dict(TEXT_METADATA))
    after = answer_in(db_session, conv, [(other, False)], metadata=dict(TEXT_METADATA))
    db_session.execute(
        text("UPDATE chat_message SET source_state = 'withdrawn', content = '' WHERE id = :m"),
        {"m": erased},
    )
    db_session.execute(
        text("UPDATE chat_message_source SET media_file_id = NULL WHERE message_id = :m"),
        {"m": erased},
    )
    unrelated = answer_in(db_session, conversation(db_session, normal_user), [(other, True)])
    db_session.commit()

    _run_all(db_session)

    row = message_row(db_session, after)
    assert (row.content, row.reasoning_content, row.source_state) == ("", None, "withdrawn")
    assert row.msg_metadata == KEPT_METADATA
    assert message_row(db_session, before).content == ANSWER
    assert message_row(db_session, unrelated).content == ANSWER


def test_a_withdrawn_answers_metadata_is_cut_to_the_count_keys_and_others_are_left(
    normal_user, db_session
):
    other = media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    withdrawn = answer_in(db_session, conv, [(other, True)], metadata=dict(TEXT_METADATA))
    live = answer_in(
        db_session,
        conversation(db_session, normal_user),
        [(other, True)],
        metadata=dict(TEXT_METADATA),
    )
    db_session.execute(
        text("UPDATE chat_message SET source_state = 'withdrawn' WHERE id = :m"), {"m": withdrawn}
    )
    db_session.commit()

    _run_all(db_session)

    assert message_row(db_session, withdrawn).msg_metadata == KEPT_METADATA
    assert message_row(db_session, live).msg_metadata == TEXT_METADATA


def test_the_batches_walk_the_conversations_by_id_and_resume_from_a_cursor(normal_user, db_session):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    convs = [_chain(db_session, normal_user, gone, other) for _ in range(5)]
    ids = [int(c[0].id) for c in convs]

    first = source_backfill.run_batch(db_session, 0, 2)
    db_session.commit()

    assert (first.last_id, first.has_more, first.conversations) == (ids[1], True, 2)
    untouched_third = _source_rows_of(db_session, convs[2][3])
    assert untouched_third == []
    second = source_backfill.run_batch(db_session, first.last_id, 2)
    third = source_backfill.run_batch(db_session, second.last_id, 2)
    db_session.commit()
    assert (second.last_id, second.has_more) == (ids[3], True)
    assert (third.last_id, third.has_more, third.conversations) == (ids[4], False, 1)
    assert all(_source_rows_of(db_session, c[3]) for c in convs)


def _source_rows_of(db_session, message_id: int) -> list[int]:
    return [
        int(r[0])
        for r in db_session.execute(
            text("SELECT media_file_id FROM chat_message_source WHERE message_id = :m"),
            {"m": message_id},
        )
    ]


# --- the task -------------------------------------------------------------------------------


@pytest.fixture
def deployment_that_ran_the_backfill(db_session):
    """What a running stack holds: the backend dispatches the task at startup and it finishes."""
    for key, value in ((backfill_task.FLAG_KEY, "true"), (backfill_task.CURSOR_KEY, "99999999")):
        db_session.execute(
            text(
                "INSERT INTO system_settings (key, value, description) VALUES (:k, :v, 'live') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ),
            {"k": key, "v": value},
        )
    db_session.commit()


@pytest.fixture
def task_world(monkeypatch, db_session):
    # The task's own flag and cursor are state of the DEPLOYMENT, not of the test: a stack that
    # started its backend has already run the backfill and set both (run 4, D-028: 9 failures).
    # Gone inside this test's savepoint, back when it rolls back.
    db_session.execute(
        text("DELETE FROM system_settings WHERE key IN (:flag, :cursor)"),
        {"flag": backfill_task.FLAG_KEY, "cursor": backfill_task.CURSOR_KEY},
    )

    @contextmanager
    def scope():
        yield db_session

    calls = SimpleNamespace(kwargs=[], options=[])

    def record(kwargs=None, **options):
        calls.kwargs.append(kwargs or {})
        calls.options.append(options)

    monkeypatch.setattr(backfill_task, "session_scope", scope)
    monkeypatch.setattr(backfill_task.backfill_chat_sources, "apply_async", record)
    return calls


def _setting(db_session, key: str) -> str | None:
    value = db_session.execute(
        text("SELECT value FROM system_settings WHERE key = :k"), {"k": key}
    ).scalar()
    return None if value is None else str(value)


def test_the_task_walks_every_batch_stores_a_cursor_and_sets_the_flag_at_the_end(
    normal_user, db_session, task_world
):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    convs = [_chain(db_session, normal_user, gone, other) for _ in range(3)]

    first = backfill_task.backfill_chat_sources.run(batch_size=2)

    assert first["has_more"] is True and _setting(db_session, backfill_task.FLAG_KEY) is None
    assert _setting(db_session, backfill_task.CURSOR_KEY) == str(first["last_id"])
    assert task_world.kwargs == [{"batch_size": 2, "after_id": first["last_id"]}]
    last = backfill_task.backfill_chat_sources.run(batch_size=2, after_id=first["last_id"])
    assert last["has_more"] is False
    assert _setting(db_session, backfill_task.FLAG_KEY) == "true"
    assert all(_source_rows_of(db_session, c[3]) for c in convs)


def test_the_task_resumes_from_the_stored_cursor_when_given_none(
    normal_user, db_session, task_world
):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    convs = [_chain(db_session, normal_user, gone, other) for _ in range(3)]
    db_session.execute(
        text(
            "INSERT INTO system_settings (key, value, description) VALUES (:k, :v, 'test cursor')"
        ),
        {"k": backfill_task.CURSOR_KEY, "v": str(convs[1][0].id)},
    )

    result = backfill_task.backfill_chat_sources.run(batch_size=10)

    assert result["conversations"] == 1  # only the conversation after the cursor
    assert _source_rows_of(db_session, convs[0][3]) == []
    assert _source_rows_of(db_session, convs[2][3])


def test_the_task_tests_start_clean_on_a_deployment_that_already_ran_the_backfill(
    normal_user, db_session, deployment_that_ran_the_backfill, task_world
):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    _chain(db_session, normal_user, gone, other)

    result = backfill_task.backfill_chat_sources.run(batch_size=500)

    assert "stopped" not in result and result["conversations"] >= 1
    assert _setting(db_session, backfill_task.FLAG_KEY) == "true"  # this run set it, not the stack


def test_the_task_stops_when_the_flag_is_set(normal_user, db_session, task_world):
    db_session.execute(
        text("INSERT INTO system_settings (key, value, description) VALUES (:k, 'true', 'done')"),
        {"k": backfill_task.FLAG_KEY},
    )

    result = backfill_task.backfill_chat_sources.run(batch_size=10)

    assert result["stopped"] == "already_complete"
    assert task_world.kwargs == []


# --- a database error does not end the chain ---------------------------------------------------


def _fail_with(monkeypatch, error: Exception) -> None:
    def boom(db, after_id, batch_size, **_):
        raise error

    monkeypatch.setattr(backfill_task.source_backfill, "run_batch", boom)


@pytest.mark.parametrize(
    "error",
    [
        OperationalError("stmt", {}, Exception("deadlock detected")),
        IntegrityError("stmt", {}, Exception("duplicate")),
    ],
    ids=["operational", "integrity"],
)
def test_a_database_error_reschedules_from_the_stored_cursor_with_a_countdown(
    db_session, task_world, monkeypatch, error
):
    _fail_with(monkeypatch, error)

    result = backfill_task.backfill_chat_sources.run(batch_size=7, after_id=40)

    assert "error" not in result and result["retry"] == 1
    # after_id None = resume from the stored cursor, not from the failed batch's start.
    assert task_world.kwargs == [{"batch_size": 7, "after_id": None, "attempt": 1}]
    assert task_world.options[0]["countdown"] == 30  # 30 s, doubling per attempt


def test_the_countdown_doubles_and_is_capped(db_session, task_world, monkeypatch):
    _fail_with(monkeypatch, OperationalError("stmt", {}, Exception("x")))

    backfill_task.backfill_chat_sources.run(batch_size=7, after_id=None, attempt=4)

    assert task_world.options[0]["countdown"] == 480
    assert task_world.kwargs[0]["attempt"] == 5


def test_the_retries_are_bounded(db_session, task_world, monkeypatch):
    _fail_with(monkeypatch, OperationalError("stmt", {}, Exception("x")))

    result = backfill_task.backfill_chat_sources.run(
        batch_size=7, after_id=None, attempt=backfill_task.MAX_RETRIES
    )

    assert result["error"] == "OperationalError" and "retry" not in result
    assert task_world.kwargs == []


def test_an_error_that_is_not_the_databases_is_not_retried(db_session, task_world, monkeypatch):
    _fail_with(monkeypatch, ValueError("a bug"))

    result = backfill_task.backfill_chat_sources.run(batch_size=7)

    assert result["error"] == "ValueError" and task_world.kwargs == []


def test_a_retry_resumes_from_the_stored_cursor_and_the_chain_goes_on_clean(
    normal_user, db_session, task_world
):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    convs = [_chain(db_session, normal_user, gone, other) for _ in range(3)]
    first = backfill_task.backfill_chat_sources.run(batch_size=1)
    assert first["last_id"] == convs[0][0].id

    resumed = backfill_task.backfill_chat_sources.run(batch_size=1, after_id=None, attempt=2)

    assert resumed["conversations"] == 1 and resumed["last_id"] == convs[1][0].id
    # The next link of the chain starts a fresh count of attempts.
    assert task_world.kwargs[-1] == {"batch_size": 1, "after_id": convs[1][0].id}


# --- a batch is capped by messages as well as by conversations ----------------------------------


def _conversation_of(db_session, owner, other, answers: int):
    conv = conversation(db_session, owner)
    for _ in range(answers):
        answer_in(db_session, conv, [(other, True)])
    return conv


def test_a_batch_stops_before_the_conversation_that_would_pass_the_message_cap(
    normal_user, db_session
):
    other = media_file(db_session, normal_user)
    big_a, big_b, small = (
        _conversation_of(db_session, normal_user, other, n) for n in (3, 3, 1)
    )  # 6, 6 and 2 messages

    first = source_backfill.run_batch(db_session, 0, 500, max_messages=8)
    second = source_backfill.run_batch(db_session, first.last_id, 500, max_messages=8)

    assert (first.last_id, first.has_more, first.conversations) == (big_a.id, True, 1)
    assert (second.last_id, second.has_more, second.conversations) == (small.id, False, 2)


def test_one_conversation_over_the_cap_is_still_processed_alone(normal_user, db_session):
    other = media_file(db_session, normal_user)
    huge = _conversation_of(db_session, normal_user, other, 3)
    after = _conversation_of(db_session, normal_user, other, 1)

    first = source_backfill.run_batch(db_session, 0, 500, max_messages=2)

    assert (first.last_id, first.has_more, first.conversations) == (huge.id, True, 1)
    assert source_backfill.run_batch(db_session, first.last_id, 500, max_messages=2).last_id == (
        after.id
    )


def test_the_default_message_cap_is_a_constant_the_task_inherits():
    assert source_backfill.MAX_MESSAGES_PER_BATCH >= 1000
