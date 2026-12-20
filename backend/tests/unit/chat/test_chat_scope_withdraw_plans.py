"""The statements an erasure runs against chat scopes and message sources plan well (#1213).

``message_source_queries.strip_scope_files`` (two UPDATEs, one per table, however many
recordings) and ``inherit_message_sources`` (one INSERT ... SELECT however long the history) are
captured and explained as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``.
The scope indexes are built by the runner after the upgrade (``chat_indexes.py``), so the world
builds them from the same specs. Needs Postgres.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest
from app_plan import app_explain
from app_plan import assert_index_used
from app_plan import capture
from app_plan import render
from library_plan import sql_ids
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.db import chat_indexes
from app.services.chat import message_source_queries as msq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED


def _build_scope_indexes(db) -> None:
    for spec in chat_indexes.CHAT_SCOPE_INDEXES:
        # The template may already hold them (the runner builds them); a plan world may not.
        db.execute(
            text(
                spec.create_sql()
                .replace(" CONCURRENTLY", "")
                .replace("INDEX ", "INDEX IF NOT EXISTS ", 1)
            )
        )
    db.execute(text("ANALYZE chat_conversation"))
    db.execute(text("ANALYZE chat_project"))


def _jit_off(db) -> None:
    # The metadata cut is one large expression: on a world this size the planner's cost estimate
    # crosses ``jit_above_cost`` and compiles it, which ``app_plan`` refuses. Rolled back with
    # the savepoint.
    db.execute(text("SET LOCAL jit = off"))


def _seed_scopes(db, owner: int, target: str) -> None:
    others = [str(uuid_pkg.uuid4()) for _ in range(3)]
    db.execute(
        text(
            "UPDATE chat_conversation SET context = CAST(:c AS jsonb) WHERE id IN "
            "(SELECT id FROM chat_conversation WHERE user_id = :o ORDER BY id LIMIT 5)"
        ),
        {"o": owner, "c": f'{{"file_uuids": ["{target}", "{others[0]}"]}}'},
    )
    db.execute(
        text("INSERT INTO chat_project (uuid, user_id, name, scope) VALUES (:u, :o, 'p', :s)"),
        {"u": uuid_pkg.uuid4(), "o": owner, "s": f'{{"file_uuids": ["{target}"]}}'},
    )


def test_stripping_a_recording_is_two_statements_through_the_scope_indexes(
    seed_session, seed_handle
):
    db, h = seed_session, seed_handle
    target = str(uuid_pkg.uuid4())
    _seed_scopes(db, h["big_a"], target)
    _build_scope_indexes(db)
    many = [target] + [str(uuid_pkg.uuid4()) for _ in range(60)]

    log = capture(db, lambda: msq.strip_scope_files(db, many))

    assert len(log) == 2, [c.statement for c in log]
    for statement, index in zip(
        log, ("ix_chat_conversation_scope_files", "ix_chat_project_scope_files"), strict=True
    ):
        plan = app_explain(db, statement, forced=True)
        assert_index_used(plan, index)
        assert "Seq Scan" not in render(plan), render(plan)


def test_stripping_changes_only_the_rows_that_name_the_recording(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    target = str(uuid_pkg.uuid4())
    _seed_scopes(db, h["big_a"], target)

    msq.strip_scope_files(db, [target])

    still = db.execute(
        text(
            "SELECT count(*) FROM chat_conversation WHERE context->'file_uuids' ? CAST(:t AS text)"
        ),
        {"t": target},
    ).scalar()
    assert still == 0
    withdrawn = db.execute(
        text("SELECT count(*) FROM chat_project WHERE scope_withdrawn_at IS NOT NULL")
    ).scalar()
    assert withdrawn == 1


def test_inheriting_history_sources_is_one_insert_read_by_message(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    history = sql_ids(
        db,
        "SELECT DISTINCT message_id FROM chat_message_source s "
        "JOIN chat_message m ON m.id = s.message_id WHERE m.conversation_id = :c "
        "ORDER BY message_id LIMIT 3",
        c=h["conversation_a"],
    )
    target = sql_ids(
        db,
        "SELECT max(id) FROM chat_message WHERE conversation_id = :c AND role = 'assistant'",
        c=h["conversation_a"],
    )[0]
    assert history

    savepoint = db.begin_nested()
    try:
        log = capture(db, lambda: msq.inherit_message_sources(db, target, history))
        assert len(log) == 1, [c.statement for c in log]
        plan = app_explain(db, log[0], analyze=True)
        assert_index_used(plan, "uq_chat_message_source_message_file")
    finally:
        savepoint.rollback()


def test_a_backfill_batch_is_four_statements_however_many_conversations_it_covers(
    seed_session, seed_handle
):
    from app.services.chat import source_backfill

    db = seed_session
    savepoint = db.begin_nested()
    try:
        small = capture(db, lambda: source_backfill.run_batch(db, 0, 5))
        large = capture(db, lambda: source_backfill.run_batch(db, 0, 200))
    finally:
        savepoint.rollback()

    assert len(small) == len(large) == 4, [c.statement for c in large]


def test_the_backfill_statements_are_read_through_the_conversation_and_source_indexes(
    seed_session, seed_handle
):
    from app.services.chat import source_backfill_queries as bq

    db = seed_session
    savepoint = db.begin_nested()
    try:
        _jit_off(db)
        (page,) = capture(db, lambda: bq.conversation_sizes_after(db, 0, 20))
        assert_index_used(app_explain(db, page), "chat_conversation_pkey")
        (inherit,) = capture(db, lambda: bq.inherit_earlier_sources(db, 0, 20))
        plan = app_explain(db, inherit, forced=True)
        assert_index_used(plan, "ix_chat_message_conversation")
        assert_index_used(plan, "uq_chat_message_source_message_file")
        (withdraw,) = capture(db, lambda: bq.withdraw_after_withdrawn(db, 0, 20))
        assert_index_used(app_explain(db, withdraw, forced=True), "ix_chat_message_conversation")
        (strip,) = capture(db, lambda: bq.strip_withdrawn_metadata(db, 0, 20))
        assert_index_used(app_explain(db, strip, forced=True), "ix_chat_message_conversation")
    finally:
        savepoint.rollback()


def test_withdrawing_one_reply_and_checking_its_inputs_are_keyed_statements(
    seed_session, seed_handle
):
    db, h = seed_session, seed_handle
    message = sql_ids(
        db,
        "SELECT max(id) FROM chat_message WHERE conversation_id = :c AND role = 'assistant'",
        c=h["conversation_a"],
    )[0]
    picks = [str(uuid_pkg.uuid4()) for _ in range(3)]
    savepoint = db.begin_nested()
    try:
        _jit_off(db)
        (withdraw,) = capture(db, lambda: msq.withdraw_message(db, message))
        assert_index_used(app_explain(db, withdraw), "chat_message_pkey")
        (check,) = capture(db, lambda: msq.sources_erased_meanwhile(db, [message], picks))
        plan = app_explain(db, check)
        assert_index_used(plan, "chat_message_pkey")
        assert "Seq Scan on media_file" not in render(plan), render(plan)
    finally:
        savepoint.rollback()
    assert msq.sources_erased_meanwhile(db, [], []) is False
    assert msq.sources_erased_meanwhile(db, [], picks) is True  # none of them exists


def test_the_withdraw_sql_and_its_parameters_are_one_definition():
    assert "jsonb_each(msg_metadata)" in msq.SAFE_METADATA_SQL
    assert msq.SAFE_METADATA_SQL in msq.WITHDRAW_SET_SQL
    assert ":keys" not in msq.SAFE_METADATA_SQL  # generated from the policy, no parameters
