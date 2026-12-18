"""Every statement of ``gdpr_erasure_queries`` reads through an index (#442, #1353).

Each public function is called on a seeded world and every statement it issued is EXPLAINed as the
request role with ``enable_seqscan = off`` (``tests/app_plan.py``). Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import app_plan
import pytest

from app.services.holds.hold_guard import held_pred
from app.services.holds.hold_guard import unheld_file_ids
from app.services.privacy import gdpr_erasure_queries as q
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user
from tests.unit.privacy.erasure_plan_support import assert_no_seq_scans
from tests.unit.privacy.erasure_plan_support import public_functions

pytestmark = pytest.mark.unit

_TABLES = (
    "user",
    "organization",
    "organization_membership",
    "media_file",
    "speaker_profile",
    "speaker_collection",
    "collection",
    "chat_conversation",
    "summary_prompt",
    "user_settings",
    "custom_vocabulary",
    "watch_source",
    "tag",
    "comment",
    "task",
    "user_hidden_media",
    "content_hold",
    "legal_acceptance",
    "erasure_ledger",
)


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "gdprplan")
    org = make_org(db_session, "gdprplan")
    return {"user": user, "org": org, "file": make_file(db_session, user, org.id)}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    user, org, media = w["user"], w["org"], w["file"]
    now = datetime.now(UTC)
    return {
        "count_legal_acceptances": lambda: q.count_legal_acceptances(db, user.id),
        "user_by_id": lambda: q.user_by_id(db, user.id),
        "organization_by_id": lambda: q.organization_by_id(db, org.id),
        "file_by_uuid": lambda: q.file_by_uuid(db, media.uuid),
        "ledger_entry_by_id": lambda: q.ledger_entry_by_id(db, 1),
        "files_of_user": lambda: q.files_of_user(db, user.id),
        "files_of_organization": lambda: q.files_of_organization(db, org.id),
        "member_files": lambda: q.member_files(db, user.id, org.id, now),
        "profiles_scope": lambda: q.profiles_scope(
            db, user_id=user.id, organization_id=org.id, created_before=now
        ).all(),
        "split_by_held_voice": lambda: q.split_by_held_voice(q.profiles_scope(db, user_id=user.id)),
        "deattribute_user_org_collections": lambda: q.deattribute_user_org_collections(db, user.id),
        "deattribute_member_collections": lambda: q.deattribute_member_collections(
            db, user.id, org.id, now
        ),
        "deattribute_member_tags": lambda: q.deattribute_member_tags(db, user.id, org.id, now),
        "user_owned_rows": lambda: q.user_owned_rows(db, user.id),
        "member_owned_rows": lambda: q.member_owned_rows(db, user.id, org.id, now),
        "comments_scope": lambda: q.comments_scope(
            db, user.id, organization_id=org.id, created_before=now
        ).all(),
        "held_comment_file_uuids": lambda: q.held_comment_file_uuids(
            db, q.comments_scope(db, user.id), held_pred()
        ),
        "delete_comments_on_files": lambda: q.delete_comments_on_files(
            q.comments_scope(db, user.id), unheld_file_ids()
        ),
        "delete_user_tasks": lambda: q.delete_user_tasks(db, user.id),
        "delete_user_hidden_media": lambda: q.delete_user_hidden_media(db, user.id),
        "delete_member_tasks": lambda: q.delete_member_tasks(db, user.id, org.id, now),
        "delete_member_hidden_media": lambda: q.delete_member_hidden_media(
            db, user.id, org.id, now
        ),
        "organization_speaker_collections": lambda: q.organization_speaker_collections(db, org.id),
        "organization_collections": lambda: q.organization_collections(db, org.id),
        "delete_organization_tags": lambda: q.delete_organization_tags(db, org.id),
        "count_memberships": lambda: q.count_memberships(db, org.id),
        "count_active_holds": lambda: q.count_active_holds(db, org.id),
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == public_functions(q)


@pytest.mark.parametrize("name", sorted(public_functions(q)))
def test_no_sequential_scan(db_session, world, name):
    assert_no_seq_scans(app_plan, db_session, _calls(db_session, world)[name], _TABLES)
