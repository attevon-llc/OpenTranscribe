"""The account services' statements plan over a library-sized world.

Every statement of ``user_deletion_queries`` (the account cascade), ``account_purge_queries`` (the
purge plan reads), ``user_setting_queries`` and the lock/sweep reads of ``user_queries`` is
captured and explained as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``.
Needs Postgres.

Asserted per statement: (a) the planner has an index to use for every table it reads (the plan
is forced off sequential scans, which proves an index *can* serve the statement even where the
seeded table is too small for the planner to choose it), (b) no spill and no JIT (``app_plan``
refuses both when it explains).

``test_the_deletion_passes_are_one_statement_per_table`` proves the cascade issues a fixed number of
statements however many files the account owns.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.services.accounts import account_purge_queries as apq
from app.services.accounts import user_deletion_queries as duq
from app.services.accounts import user_queries as uq
from app.services.accounts import user_setting_queries as usq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user", "task")
#: Statements explained as the planner chooses (not forced off sequential scans): forcing makes the
#: estimated cost so high that the plan is JIT-compiled, which ``app_plan`` refuses.
NATURAL = {"held_file_ids"}


def _calls(db: Any, h: Any) -> dict[str, Callable[[], object]]:
    uid = h["big_a"]
    # An account with nothing attached: the call really runs, so a delete must not hit a foreign key.
    bare = h["directory_a"]
    fid = int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": uid}
        ).scalar_one()
    )
    fids = [fid + i for i in range(10)]
    cutoff = datetime.now(UTC) - timedelta(days=90)
    return {
        "speaker_ids_and_uuids": lambda: duq.speaker_ids_and_uuids(db, uid),
        "detach_segments_from_speakers": lambda: duq.detach_segments_from_speakers(db, [-1, -2]),
        "delete_speakers_of_user": lambda: duq.delete_speakers_of_user(db, bare),
        "speaker_collection_ids": lambda: duq.speaker_collection_ids(db, uid),
        "delete_speaker_collection_members": lambda: duq.delete_speaker_collection_members(
            db, [-1]
        ),
        "delete_speaker_collections_of_user": lambda: duq.delete_speaker_collections_of_user(
            db, bare
        ),
        "deattribute_org_collections": lambda: duq.deattribute_org_collections(db, uid),
        "personal_collection_ids": lambda: duq.personal_collection_ids(db, uid),
        "delete_collection_members": lambda: duq.delete_collection_members(db, [-1]),
        "delete_collections_of_user": lambda: duq.delete_collections_of_user(db, bare),
        "delete_speaker_profiles_of_user": lambda: duq.delete_speaker_profiles_of_user(db, bare),
        "delete_comments_of_user": lambda: duq.delete_comments_of_user(db, bare),
        "delete_tasks_of_user": lambda: duq.delete_tasks_of_user(db, bare),
        "delete_summary_prompts_of_user": lambda: duq.delete_summary_prompts_of_user(db, bare),
        "held_file_ids": lambda: duq.held_file_ids(db, h["small_member_a"]),
        "commented_held_file_ids": lambda: duq.commented_held_file_ids(db, uid),
        "media_file_ids_of_user": lambda: duq.media_file_ids_of_user(db, uid),
        "delete_segments_of_files": lambda: duq.delete_segments_of_files(db, fids),
        "delete_file_tags_of_files": lambda: duq.delete_file_tags_of_files(db, fids),
        "delete_analytics_of_files": lambda: duq.delete_analytics_of_files(db, fids),
        "delete_comments_on_files": lambda: duq.delete_comments_on_files(db, fids),
        "delete_tasks_on_files": lambda: duq.delete_tasks_on_files(db, fids),
        "file_uuids_of_ids": lambda: duq.file_uuids_of_ids(db, fids),
        "delete_media_files_of_user": lambda: duq.delete_media_files_of_user(db, bare),
        "organization_ids_of_user": lambda: duq.organization_ids_of_user(db, uid),
        "media_file_addresses": lambda: apq.media_file_addresses(db, uid),
        "avatar_paths": lambda: apq.avatar_paths(db, uid),
        "purge_speaker_uuids": lambda: apq.speaker_uuids(db, uid),
        "profile_uuids": lambda: apq.profile_uuids(db, uid),
        "cluster_uuids": lambda: apq.cluster_uuids(db, uid),
        "lock_active_super_admin_ids": lambda: uq.lock_active_super_admin_ids(db),
        "count_inactive_users": lambda: uq.count_inactive_users(db, cutoff),
        "oldest_inactive_users": lambda: uq.oldest_inactive_users(db, cutoff, 100),
        "find_user_setting": lambda: usq.find_user_setting(db, uid, "k"),
        "list_user_settings": lambda: usq.list_user_settings(db, uid, ["k"]),
        "user_setting_values": lambda: usq.user_setting_values(db, uid, ["k"]),
        "upsert_user_settings": lambda: usq.upsert_user_settings(db, uid, {"k": "v"}),
        "delete_user_settings": lambda: usq.delete_user_settings(db, uid, ["k"]),
        "list_settings_holding_value": lambda: usq.list_settings_holding_value(db, "k", ["v"]),
        "list_user_settings_with_value": lambda: usq.list_user_settings_with_value(
            db, [uid], "k", "v"
        ),
        "delete_settings_holding_value": lambda: usq.delete_settings_holding_value(db, "k", "v"),
        "list_user_ids_holding_value": lambda: usq.list_user_ids_holding_value(db, "k", "v"),
        "users_by_id": lambda: usq.users_by_id(db, [uid]),
        "user_id_by_uuid": lambda: usq.user_id_by_uuid(db, uuid.UUID(int=1)),
        "list_user_settings_for_users": lambda: usq.list_user_settings_for_users(db, [uid], "k"),
        "list_shared_org_context_flags": lambda: usq.list_shared_org_context_flags(
            db, uid, h["org_a"]
        ),
        "find_shared_org_context_flag": lambda: usq.find_shared_org_context_flag(
            db, uid, h["org_a"]
        ),
    }


CASE_NAMES = [
    "speaker_ids_and_uuids",
    "detach_segments_from_speakers",
    "delete_speakers_of_user",
    "speaker_collection_ids",
    "delete_speaker_collection_members",
    "delete_speaker_collections_of_user",
    "deattribute_org_collections",
    "personal_collection_ids",
    "delete_collection_members",
    "delete_collections_of_user",
    "delete_speaker_profiles_of_user",
    "delete_comments_of_user",
    "delete_tasks_of_user",
    "delete_summary_prompts_of_user",
    "held_file_ids",
    "commented_held_file_ids",
    "media_file_ids_of_user",
    "delete_segments_of_files",
    "delete_file_tags_of_files",
    "delete_analytics_of_files",
    "delete_comments_on_files",
    "delete_tasks_on_files",
    "file_uuids_of_ids",
    "delete_media_files_of_user",
    "organization_ids_of_user",
    "media_file_addresses",
    "avatar_paths",
    "purge_speaker_uuids",
    "profile_uuids",
    "cluster_uuids",
    "lock_active_super_admin_ids",
    "count_inactive_users",
    "oldest_inactive_users",
    "find_user_setting",
    "list_user_settings",
    "user_setting_values",
    "upsert_user_settings",
    "delete_user_settings",
    "list_settings_holding_value",
    "list_user_settings_with_value",
    "delete_settings_holding_value",
    "list_user_ids_holding_value",
    "users_by_id",
    "user_id_by_uuid",
    "list_user_settings_for_users",
    "list_shared_org_context_flags",
    "find_shared_org_context_flag",
]


@pytest.mark.parametrize("name", CASE_NAMES)
def test_each_account_statement_has_an_index_to_use(seed_session, seed_handle, name):
    calls = _calls(seed_session, seed_handle)
    assert set(calls) == set(CASE_NAMES)
    captured = [
        c for c in capture(seed_session, calls[name]) if "SAVEPOINT" not in c.statement.upper()
    ]
    assert captured, "the call issued no statement"
    for statement in captured:
        if name in NATURAL:
            assert_no_seq_scan(app_explain(seed_session, statement, analyze=True), BIG_TABLES)
        else:
            assert_no_seq_scan(app_explain(seed_session, statement, forced=True))


def test_the_deletion_passes_are_one_statement_per_table(seed_session, seed_handle):
    db = seed_session
    uid = seed_handle["big_a"]
    first = int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": uid}
        ).scalar_one()
    )
    for count in (3, 300):
        ids = list(range(first, first + count))
        for call in (
            lambda ids=ids: duq.delete_segments_of_files(db, ids),
            lambda ids=ids: duq.delete_file_tags_of_files(db, ids),
            lambda ids=ids: duq.delete_analytics_of_files(db, ids),
            lambda ids=ids: duq.delete_comments_on_files(db, ids),
            lambda ids=ids: duq.delete_tasks_on_files(db, ids),
            lambda ids=ids: duq.file_uuids_of_ids(db, ids),
        ):
            statements = [c for c in capture(db, call) if "SAVEPOINT" not in c.statement.upper()]
            assert len(statements) == 1, [c.statement[:80] for c in statements]
