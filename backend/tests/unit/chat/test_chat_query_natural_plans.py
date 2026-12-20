"""The chat conversation, message and message-source queries plan well on a library-sized world.

Every statement of ``chat/conversation_queries.py`` and ``chat/message_source_queries.py`` is
captured and explained in natural mode as the request role (``app_plan``) over
``plan_worlds.LIBRARY_SEED``: 5,000 messages in 500 conversations, 5,000 message sources, 50,000
files over 52 owners, statistics included. Needs Postgres. Scope resolution and the counted
tier's Postgres side are ``test_chat_scope_query_plans.py``.

Per statement, where it applies: (a) the index that should serve it is read, (b) no sequential
scan of a big table (``media_file``, ``transcript_segment``, ``speaker``, ``chat_message``,
``user``), (d) no spill and no JIT (``app_plan`` refuses both), (e) a page reads far fewer rows
than the table holds, (f) a statement budget where a call takes a set. ``chat_conversation`` (500
rows), ``chat_project`` and ``user_setting`` are small here, so a sequential scan of them is not
refused. Writes are explained in a rolled-back savepoint against the rows they really change.
"""

from __future__ import annotations

from typing import Any

import plan_worlds as pw
import pytest
from app_plan import Captured
from app_plan import app_explain
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import render
from app_plan import rows_read
from app_plan import scanned
from library_plan import BIG_TABLES
from library_plan import READY_FILES
from library_plan import assert_pick_scoped
from library_plan import plan_of
from library_plan import reads_one_of
from library_plan import sql_ids
from library_plan import sql_one
from library_plan import sql_strs
from plan_worlds import LIBRARY_SEED
from plan_worlds import indexes_led_by
from sqlalchemy import text

from app.models.chat import ChatProject
from app.models.prompt import UserSetting
from app.models.user_llm_settings import UserLLMSettings
from app.services.chat import conversation_queries as cvq
from app.services.chat import message_source_queries as msq
from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

PAGE = 20
POINT = 10


def _write_plan(db, call) -> dict[str, Any]:
    """The plan of a one-statement write, captured in a rolled-back savepoint so EXPLAIN
    ANALYZE meets the rows the write really changes."""
    savepoint = db.begin_nested()
    try:
        captured: list[Captured] = capture(db, call)
    finally:
        savepoint.rollback()
    (statement,) = captured
    # The withdraw statements carry the metadata cut (one large expression), whose cost estimate
    # can cross ``jit_above_cost``; ``app_plan`` refuses a JIT-compiled plan.
    explaining = db.begin_nested()
    try:
        db.execute(text("SET LOCAL jit = off"))
        plan: dict[str, Any] = app_explain(db, statement, analyze=True)
    finally:
        explaining.rollback()
    assert_no_seq_scan(plan, BIG_TABLES)
    return plan


# --- conversations --------------------------------------------------------------------------


def test_a_conversation_and_its_messages_are_read_by_the_conversation(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    conv = h["conversation_a"]
    uuid = sql_one(db, "SELECT uuid FROM chat_conversation WHERE id = :c", c=conv)
    by_conversation = indexes_led_by(db, "chat_message", "conversation_id")

    found = cvq.find_user_conversation(db, str(uuid), h["big_a"])
    assert found is not None and found.id == conv
    assert cvq.find_user_conversation(db, str(uuid), h["big_b"]) is None
    plan_of(db, lambda: cvq.find_user_conversation(db, str(uuid), h["big_a"]))

    each = pw.CHAT_MESSAGES_PER_CONVERSATION
    for call, size in (
        (lambda: cvq.visible_messages(db, conv), each),
        (lambda: cvq.recent_history(db, conv, 3), 6),
        (lambda: cvq.message_page(db, conv, cursor=None, limit=4)[0], 4),
    ):
        assert len(call()) == size
        plan = plan_of(db, call)
        reads_one_of(plan, by_conversation)
        assert scanned(plan) <= 2 * each, render(plan)

    last = cvq.last_user_message(db, conv)
    assert last is not None and last.role == "user"
    plan = plan_of(db, lambda: cvq.last_user_message(db, conv))
    reads_one_of(plan, by_conversation)
    newest = cvq.newest_message_id(db, conv)
    assert newest == sql_one(
        db, "SELECT max(id) FROM chat_message WHERE conversation_id = :c", c=conv
    )
    plan = plan_of(db, lambda: cvq.newest_message_id(db, conv))
    reads_one_of(plan, by_conversation)
    assert scanned(plan) <= 2, render(plan)

    message_uuid = str(last.uuid)
    assert cvq.find_user_message(db, conv, message_uuid) is last
    plan_of(db, lambda: cvq.find_user_message(db, conv, message_uuid))
    assert cvq.message_owned_in_tenant(db, message_uuid, h["big_a"], h["org_a"]) is True
    assert cvq.message_owned_in_tenant(db, message_uuid, h["big_a"], None) is False
    plan = plan_of(
        db, lambda: cvq.message_owned_in_tenant(db, message_uuid, h["big_a"], h["org_a"])
    )
    assert scanned(plan) < POINT, render(plan)


def test_a_sidebar_page_and_its_message_counts(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    def page() -> tuple[list[Any], str | None]:
        return cvq.list_conversation_page(
            db,
            user_id=h["big_a"],
            organization_id=h["org_a"],
            archived=False,
            title_filter=None,
            limit=PAGE,
            cursor=None,
        )

    rows, cursor = page()
    assert len(rows) == PAGE and cursor is not None
    plan_of(db, page)
    ids = [int(r.id) for r in rows]
    counts = cvq.message_counts(db, ids)
    assert counts == dict.fromkeys(ids, pw.CHAT_MESSAGES_PER_CONVERSATION)
    plan = plan_of(db, lambda: cvq.message_counts(db, ids))
    reads_one_of(plan, indexes_led_by(db, "chat_message", "conversation_id"))
    assert scanned(plan) < 10 * PAGE * pw.CHAT_MESSAGES_PER_CONVERSATION, render(plan)


def test_message_counts_cost_the_same_statements_for_any_page_size(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    ids = sql_ids(
        db, "SELECT id FROM chat_conversation WHERE user_id = :o ORDER BY id", o=h["big_a"]
    )
    result: dict[int, int] = {}

    def call(size: int) -> None:
        result.clear()
        result.update(cvq.message_counts(db, ids[:size]))

    def control(size: int) -> None:
        assert len(result) == size, f"control: {len(result)} conversations counted, {size} asked"

    count_at_two_sizes(call, db.connection(), budget=1, control=control)


def test_superseding_a_turn_touches_only_its_conversations_messages(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    conv = h["conversation_a"]
    ids = sql_ids(db, "SELECT id FROM chat_message WHERE conversation_id = :c ORDER BY id", c=conv)
    by_conversation = indexes_led_by(db, "chat_message", "conversation_id")

    plan = _write_plan(db, lambda: cvq.supersede_assistant_replies_after(db, conv, ids[3]))
    reads_one_of(plan, by_conversation)
    assert rows_read(plan, "chat_message") <= len(ids), render(plan)
    plan = _write_plan(
        db, lambda: cvq.supersede_message_range(db, conv, first_id=ids[2], last_id=ids[5])
    )
    reads_one_of(plan, by_conversation)
    assert rows_read(plan, "chat_message") <= len(ids), render(plan)

    cvq.supersede_message_range(db, conv, first_id=ids[2], last_id=ids[5])
    assert len(cvq.visible_messages(db, conv)) == len(ids) - 4


def test_the_reachable_pick_count_reads_the_picks_by_uuid(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    picks = sql_strs(db, READY_FILES + " LIMIT 5", o=h["big_a"], org=h["org_a"])
    theirs = sql_strs(db, READY_FILES + " LIMIT 2", o=h["big_b"], org=h["org_b"])

    def count(uuids: list[str]) -> int:
        return cvq.reachable_file_count(db, uuids, user_id=h["big_a"], organization_id=h["org_a"])

    assert count(picks + theirs) == len(picks)
    plan = plan_of(db, lambda: count(picks + theirs))
    reads_one_of(plan, indexes_led_by(db, "media_file", "uuid"))
    assert_pick_scoped(db, plan, h["big_a"], len(picks + theirs))


def test_projects_and_preferences_are_read_by_their_owner(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["big_a"], h["org_a"]
    project = ChatProject(user_id=me, organization_id=org, name="lib project")
    db.add(project)
    db.flush()
    attached = sql_ids(
        db, "SELECT id FROM chat_conversation WHERE user_id = :o ORDER BY id LIMIT 3", o=me
    )
    db.execute(
        text("UPDATE chat_conversation SET project_id = :p WHERE id = ANY(CAST(:c AS integer[]))"),
        {"p": project.id, "c": attached},
    )
    db.add(UserSetting(user_id=me, setting_key="chat.system_prompt", setting_value="be brief"))
    db.flush()

    assert cvq.find_user_project(db, str(project.uuid), me) is project
    plan_of(db, lambda: cvq.find_user_project(db, str(project.uuid), me))
    assert [p.id for p in cvq.list_user_projects(db, me, include_archived=False)] == [project.id]
    plan_of(db, lambda: cvq.list_user_projects(db, me, include_archived=False))
    assert cvq.conversation_counts(db, [project.id]) == {project.id: 3}
    plan_of(db, lambda: cvq.conversation_counts(db, [project.id]))
    _write_plan(db, lambda: cvq.detach_conversations(db, project.id))
    cvq.detach_conversations(db, project.id)
    assert cvq.conversation_counts(db, [project.id]) == {}

    keys = ["chat.system_prompt", "chat.other"]
    assert [s.setting_value for s in cvq.setting_rows(db, me, keys)] == ["be brief"]
    plan_of(db, lambda: cvq.setting_rows(db, me, keys))


def test_an_llm_connection_is_found_by_its_key(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    config = UserLLMSettings(user_id=h["big_a"], name="lib llm", provider="ollama", model_name="m")
    db.add(config)
    db.flush()

    assert cvq.llm_config_uuid_for_id(db, config.id) == str(config.uuid)
    plan_of(db, lambda: cvq.llm_config_uuid_for_id(db, config.id))
    assert cvq.usable_llm_config_id(db, str(config.uuid), h["big_a"], h["org_a"]) == config.id
    assert cvq.usable_llm_config_id(db, str(config.uuid), h["big_b"], h["org_b"]) is None
    plan_of(db, lambda: cvq.usable_llm_config_id(db, str(config.uuid), h["big_a"], h["org_a"]))


# --- message sources (issue #1213) ----------------------------------------------------------


def test_marking_a_destroyed_files_answers_starts_from_the_file_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    file_id = h["sourced_file_a"]
    derived = sql_one(
        db,
        "SELECT count(DISTINCT message_id) FROM chat_message_source WHERE media_file_id = :f",
        f=file_id,
    )
    assert derived > 0

    for write in (
        lambda: msq.mark_messages_for_files(db, [file_id]),
        lambda: msq.withdraw_messages_for_files(db, [file_id]),
    ):
        plan = _write_plan(db, write)
        assert_index_used(plan, "ix_chat_message_source_file")
        assert rows_read(plan, "chat_message") <= 2 * derived, render(plan)
    assert msq.mark_messages_for_files(db, [file_id]) == derived


def test_the_orphan_sweep_reads_only_the_orphaned_sources(seed_session, seed_handle):
    db = seed_session
    orphans = sql_one(
        db,
        "SELECT count(DISTINCT message_id) FROM chat_message_source WHERE media_file_id IS NULL",
    )
    assert orphans > 0

    plan = _write_plan(db, lambda: msq.mark_orphaned_messages(db))
    assert_index_used(plan, "ix_chat_message_source_orphan")
    assert rows_read(plan, "chat_message") <= 2 * orphans, render(plan)
    assert msq.mark_orphaned_messages(db) == orphans


def test_linking_an_answer_and_reading_a_pages_takedowns(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    message = sql_one(
        db,
        "SELECT max(id) FROM chat_message WHERE conversation_id = :c AND role = 'assistant'",
        c=h["conversation_a"],
    )
    picks = sql_strs(db, READY_FILES + " OFFSET 300 LIMIT 3", o=h["big_a"], org=h["org_a"])
    pairs = [(picks[0], True), (picks[1], False), (picks[2], False)]

    plan = _write_plan(db, lambda: msq.insert_message_sources(db, message, pairs))
    reads_one_of(plan, indexes_led_by(db, "media_file", "uuid"))
    msq.insert_message_sources(db, message, pairs)
    linked = sql_one(
        db, "SELECT count(*) FROM chat_message_source WHERE message_id = :m", m=message
    )
    assert linked >= len(pairs)

    page = sql_ids(
        db,
        "SELECT id FROM chat_message WHERE conversation_id = :c ORDER BY id",
        c=h["conversation_a"],
    )
    db.execute(text("UPDATE media_file SET is_quarantined = true WHERE uuid = :u"), {"u": picks[0]})
    assert msq.quarantined_source_message_ids(db, page) == {message}
    plan = plan_of(db, lambda: msq.quarantined_source_message_ids(db, page))
    # Either side of the join may lead: the page's sources by message, or the files under
    # takedown (a partial index) and their sources by file. Both are keyed and bounded; which
    # one is cheaper depends on how many files are quarantined, so the plan may name either.
    keyed = indexes_led_by(db, "chat_message_source", "message_id") | indexes_led_by(
        db, "chat_message_source", "media_file_id"
    )
    reads_one_of(plan, keyed)
    assert rows_read(plan, "chat_message_source") <= 10 * len(page), render(plan)
    assert scanned(plan) < 10 * len(page), render(plan)
