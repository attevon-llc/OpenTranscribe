"""The queries lane L2 added use an index (issue #1132, plan 7.1 and 7.3). Needs Postgres.

The same method as ``test_privacy_rights_query_plans.py``: each call is captured, then EXPLAINed
with ``enable_seqscan = off``; a plan that still reads a large table sequentially has no usable
index. Run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import select

from app.models.media import MediaFile
from app.models.privacy_export import PrivacyExport
from app.models.speaker import Speaker
from app.models.speaker import SpeakerMatch
from app.models.speaker import SpeakerProfile
from app.services.erasure_receipt.capture import export_targets
from app.services.erasure_receipt.types import ErasureScope
from app.services.privacy import export_queries as export
from app.services.privacy import profile_privacy_queries as profiles
from app.services.privacy.purge_scope import PurgeScope
from app.services.privacy.purge_voiceprints_queries import matches_touching
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

_TABLES = (
    "speaker_profile",
    "speaker",
    "speaker_match",
    "media_file",
    "privacy_export",
    '"user"',
)
_NOW = datetime(2026, 12, 9, tzinfo=UTC)


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "lcplan")
    media = make_file(db_session, user)
    profile = SpeakerProfile(user_id=user.id, name=f"lc-{uuid.uuid4().hex[:6]}")
    db_session.add(profile)
    db_session.flush()
    speaker = Speaker(
        user_id=user.id, media_file_id=media.id, name="SPEAKER_00", profile_id=profile.id
    )
    db_session.add(speaker)
    db_session.flush()
    job, _ = export.insert_or_get_active(db_session, user_id=user.id, scope="account")
    return {"user": user, "file": media, "profile": profile, "speaker": speaker, "export": job}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    uid, pid = w["user"].id, w["profile"].id
    scope = PurgeScope(
        kind="profile",
        profile_ids=(pid,),
        profile_uuids=(str(w["profile"].uuid),),
        speaker_ids=(w["speaker"].id,),
        user_id=uid,
    )
    in_scope = select(Speaker.id).where(*scope.speaker_filters())
    return {
        "stale_profiles_batch_skip_erased": lambda: profiles.stale_profiles_batch(
            db, _NOW, None, 200, skip_erased=True
        ),
        "owner_and_org_uuids": lambda: profiles.owner_and_org_uuids(db, uid, None),
        "mark_failed_batch": lambda: export.mark_failed_batch(db, [w["export"].id], "stale"),
        "export_targets_member": lambda: export_targets(
            db, ErasureScope(kind="org_member", user_id=uid, organization_id=1)
        ),
        "scope_speakers": lambda: db.execute(in_scope).all(),
        "scope_files": lambda: db.execute(
            select(MediaFile.id).where(*scope.sql_filters(MediaFile))
        ).all(),
        "scope_matches": lambda: db.execute(
            select(SpeakerMatch.id).where(SpeakerMatch.id.in_(matches_touching(in_scope)))
        ).all(),
    }


_NAMES = [
    "stale_profiles_batch_skip_erased",
    "owner_and_org_uuids",
    "mark_failed_batch",
    "export_targets_member",
    "scope_speakers",
    "scope_files",
    "scope_matches",
]


@pytest.mark.parametrize("name", _NAMES)
def test_no_sequential_scan(db_session, world, name):
    calls = _calls(db_session, world)
    assert set(calls) == set(_NAMES)
    plan = explain_last(db_session, calls[name], forced=True)
    assert_no_seq_scan(plan, _TABLES)


def test_the_export_target_query_reads_the_exports_by_user(db_session, world):
    plan = explain_last(
        db_session,
        lambda: db_session.execute(
            select(PrivacyExport.object_key).where(PrivacyExport.user_id == world["user"].id)
        ).all(),
        forced=True,
    )
    assert_index_used(plan, "ix_privacy_export_user_id")
