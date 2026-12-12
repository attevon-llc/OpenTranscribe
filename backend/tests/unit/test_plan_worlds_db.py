"""The shared library world is shaped the way ``plan_worlds`` says. Needs Postgres.

Natural-mode plan tests are only as meaningful as the world they read: a recipe that silently
seeded one owner, or no segments, would let every plan pass on a table too small to weigh.
"""

from __future__ import annotations

import plan_worlds as pw
import pytest
from plan_worlds import LIBRARY_SEED
from plan_worlds import indexes_led_by
from sqlalchemy import text

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED


def _count(db, sql: str, **params) -> int:
    return int(db.execute(text(sql), params).scalar_one())


def test_the_heavy_and_light_owners_hold_the_files_described(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    per_owner = dict(
        db.execute(
            text(
                "SELECT user_id, count(*) FROM media_file WHERE storage_path LIKE 'plan-lib/%' "
                "GROUP BY user_id"
            )
        ).all()
    )

    assert per_owner[h["big_a"]] == pw.BIG_FILES
    assert per_owner[h["big_b"]] == pw.BIG_FILES
    assert sorted(set(per_owner.values())) == [pw.SMALL_FILES, pw.BIG_FILES]
    assert len(per_owner) == 2 + pw.SMALL_USERS
    personal = _count(
        db,
        "SELECT count(*) FROM media_file WHERE user_id = :u AND organization_id IS NULL",
        u=h["big_a"],
    )
    assert personal == pw.BIG_FILES // 10


def test_speakers_segments_and_chat_have_the_described_volume(seed_session):
    db = seed_session
    files = 2 * pw.BIG_FILES + pw.SMALL_USERS * pw.SMALL_FILES
    speakers = _count(
        db,
        "SELECT count(*) FROM speaker s JOIN media_file m ON m.id = s.media_file_id "
        "WHERE m.storage_path LIKE 'plan-lib/%'",
    )
    segmented = _count(
        db,
        "SELECT count(DISTINCT t.media_file_id) FROM transcript_segment t "
        "JOIN media_file m ON m.id = t.media_file_id WHERE m.storage_path LIKE 'plan-lib/%'",
    )
    messages = _count(
        db,
        "SELECT count(*) FROM chat_message x JOIN chat_conversation c "
        "ON c.id = x.conversation_id WHERE c.title LIKE 'lib chat %'",
    )

    assert speakers == files * pw.SPEAKERS_PER_FILE
    assert segmented == 2 * pw.SEGMENTED_FILES_PER_BIG
    assert messages == pw.CHAT_MESSAGES


def test_every_file_sits_in_one_collection_of_its_own_tenant(seed_session):
    misplaced = _count(
        seed_session,
        "SELECT count(*) FROM media_file m LEFT JOIN collection_member cm "
        "ON cm.media_file_id = m.id LEFT JOIN collection c ON c.id = cm.collection_id "
        "WHERE m.storage_path LIKE 'plan-lib/%' AND (c.id IS NULL "
        "OR c.organization_id IS DISTINCT FROM m.organization_id OR c.user_id <> m.user_id)",
    )

    assert misplaced == 0


def test_the_handle_names_a_shared_file_and_a_restricted_collection(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    shared = _count(
        db,
        "SELECT count(*) FROM collection_member m JOIN collection_share s "
        "ON s.collection_id = m.collection_id WHERE m.media_file_id = :f AND s.target_user_id = :u",
        f=h["shared_file_a"],
        u=h["small_member_a"],
    )
    restricted = db.execute(
        text("SELECT visibility, organization_id FROM collection WHERE id = :c"),
        {"c": h["restricted_collection_a"]},
    ).one()

    assert shared == 1
    assert tuple(restricted) == ("restricted", h["org_a"])


def test_sessions_are_mostly_spent_as_sign_ins_leave_them(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    total = _count(db, "SELECT count(*) FROM refresh_token WHERE user_id = :u", u=h["big_a"])
    active = _count(
        db,
        "SELECT count(*) FROM refresh_token WHERE user_id = :u AND revoked_at IS NULL "
        "AND expires_at > now()",
        u=h["big_a"],
    )

    assert total == pw.SESSIONS_BIG
    assert active == pw.ACTIVE_SESSIONS_BIG


def test_every_file_has_its_transcription_task_in_the_state_its_status_implies(seed_session):
    db = seed_session
    by_state = dict(
        db.execute(
            text(
                "SELECT m.status || '/' || t.status, count(*) FROM task t "
                "JOIN media_file m ON m.id = t.media_file_id "
                "WHERE t.task_type = 'transcription' AND m.storage_path LIKE 'plan-lib/%' "
                "GROUP BY 1"
            )
        ).all()
    )
    files = _count(db, "SELECT count(*) FROM media_file WHERE storage_path LIKE 'plan-lib/%'")
    summaries = _count(
        db,
        "SELECT count(*) FROM task t JOIN media_file m ON m.id = t.media_file_id "
        "WHERE t.task_type = 'summarization' AND m.storage_path LIKE 'plan-lib/%'",
    )
    even_completed = _count(
        db,
        "SELECT count(*) FROM media_file WHERE storage_path LIKE 'plan-lib/%' "
        "AND status = 'completed' AND id % 2 = 0",
    )

    assert set(by_state) == {"completed/completed", "processing/in_progress", "error/failed"}
    assert sum(by_state.values()) == files
    assert summaries == even_completed > 0


def test_indexes_led_by_names_the_scope_indexes_and_refuses_a_column_with_none(seed_session):
    assert indexes_led_by(seed_session, "refresh_token", "user_id")
    with pytest.raises(AssertionError, match="no index"):
        indexes_led_by(seed_session, "refresh_token", "user_agent")
