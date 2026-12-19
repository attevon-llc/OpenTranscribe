"""Every export and request-link read uses an index (issues #1132, #796). Needs Postgres.

Same method as ``test_privacy_rights_query_plans.py``: each call is captured, then EXPLAINed with
``enable_seqscan = off``; a plan that still reads one of the large tables sequentially has no
usable index for that query. Run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last

from app.models.chat import ChatConversation
from app.models.speaker import SpeakerProfile
from app.services.privacy import dsr_link_queries as links
from app.services.privacy import dsr_queries
from app.services.privacy import export_collect_queries as q
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

_TABLES = (
    "media_file",
    "file_tag",
    "collection_member",
    "speaker",
    "speaker_profile",
    "voiceprint_consent_record",
    "chat_conversation",
    "chat_message",
    "data_subject_request",
    "privacy_export",
    "erasure_ledger",
    '"user"',
    "organization_membership",
)


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "expplan")
    media = make_file(db_session, user)
    profile = SpeakerProfile(user_id=user.id, name=f"plan-{uuid.uuid4().hex[:6]}")
    conversation = ChatConversation(user_id=user.id, title="t")
    db_session.add_all([profile, conversation])
    db_session.flush()
    return {"user": user, "file": media, "profile": profile, "conversation": conversation}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    uid, fid, pid, cid = w["user"].id, w["file"].id, w["profile"].id, w["conversation"].id
    nil = uuid.uuid4()
    return {
        "file_page": lambda: q.file_page(db, uid, None, 10**9, 25),
        "file_page_org": lambda: q.file_page(db, uid, 1, None, 25),
        "unavailable_file_page": lambda: q.unavailable_file_page(db, uid, None, None, 200),
        "tags_by_file": lambda: q.tags_by_file(db, [fid]),
        "collections_by_file": lambda: q.collections_by_file(db, [fid], uid),
        "profile_page": lambda: q.profile_page(db, uid, None, None, 200),
        "occurrences_by_profile": lambda: q.occurrences_by_profile(db, [pid], uid),
        "consent_record_page": lambda: q.consent_record_page(db, uid, None, None, 200),
        "profile_consent_record_page": lambda: q.profile_consent_record_page(db, pid, None, 200),
        "conversation_page": lambda: q.conversation_page(db, uid, None, None, 50),
        "messages_by_conversation": lambda: q.messages_by_conversation(db, [cid]),
        "organization_uuid": lambda: q.organization_uuid(db, 1),
        "export_owner": lambda: links.export_owner(db, nil),
        "ledger_subject": lambda: links.ledger_subject(db, nil),
        "consent_record_owner": lambda: links.consent_record_owner(db, nil),
        "user_by_uuid": lambda: q.user_by_uuid(db, nil),
        "member_by_uuid": lambda: q.member_by_uuid(db, nil, 1),
        "owned_profile": lambda: q.owned_profile(db, nil, uid),
        "profile_uuids": lambda: q.profile_uuids(db, [pid]),
        "requests_for_subject_page": lambda: dsr_queries.requests_for_subject_page(
            db, uid, None, 200
        ),
    }


_NAMES = [
    "file_page",
    "file_page_org",
    "unavailable_file_page",
    "tags_by_file",
    "collections_by_file",
    "profile_page",
    "occurrences_by_profile",
    "consent_record_page",
    "profile_consent_record_page",
    "conversation_page",
    "messages_by_conversation",
    "organization_uuid",
    "export_owner",
    "ledger_subject",
    "consent_record_owner",
    "requests_for_subject_page",
    "user_by_uuid",
    "member_by_uuid",
    "owned_profile",
    "profile_uuids",
]


@pytest.mark.parametrize("name", _NAMES)
def test_no_sequential_scan(db_session, world, name):
    calls = _calls(db_session, world)
    assert set(calls) == set(_NAMES)
    plan = explain_last(db_session, calls[name], forced=True)
    assert_no_seq_scan(plan, _TABLES)
