"""Every privacy-rights repository query uses an index (issue #1132, plan 7.1). Needs Postgres.

Each call is captured as it runs, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads one of the large tables sequentially has no
usable index for that query. Run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import text

from app.models.speaker import SpeakerProfile
from app.models.voiceprint_consent_record import RETENTION_SWEEP_SWITCH
from app.services.privacy import consent_record_queries as consent
from app.services.privacy import dsr_queries as dsr
from app.services.privacy import export_queries as export
from app.services.privacy import profile_privacy_queries as profiles
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

_TABLES = (
    "voiceprint_consent_record",
    "data_subject_request",
    "privacy_export",
    "speaker_profile",
    "speaker",
    "media_file",
    '"user"',
)
_NOW = datetime(2026, 12, 9, tzinfo=UTC)


@pytest.fixture
def world(db_session) -> dict[str, Any]:
    user = make_user(db_session, "privplan")
    media = make_file(db_session, user)
    profile = SpeakerProfile(user_id=user.id, name=f"plan-{uuid.uuid4().hex[:6]}")
    db_session.add(profile)
    db_session.flush()
    record = consent.insert_record(
        db_session,
        subject_kind="profile",
        speaker_profile_id=profile.id,
        subject_uuid=profile.uuid,
        action="grant",
        purpose="cross_recording_identification",
        lawful_basis="consent",
        method="subject_self",
        notice_key="voiceprint-upload-statement",
        notice_version="1",
        notice_sha256="b" * 64,
        recorded_by_user_id=user.id,
    )
    request = dsr.insert_request(
        db_session,
        kind="export",
        channel="self_service",
        subject_user_id=user.id,
        subject_user_uuid=user.uuid,
        due_at=_NOW + timedelta(days=30),
    )
    job, _ = export.insert_or_get_active(db_session, user_id=user.id, scope="account")
    return {
        "user": user,
        "file": media,
        "profile": profile,
        "record": record,
        "dsr": request,
        "export": job,
    }


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    uid, pid = w["user"].id, w["profile"].id
    return {
        "set_profile_consent": lambda: consent.set_profile_consent(db, pid, "granted", None),
        "set_profile_restricted": lambda: consent.set_profile_restricted(db, pid, True),
        "latest_for_profile": lambda: consent.latest_for_profile(db, pid),
        "records_for_profile_page": lambda: consent.records_for_profile_page(db, pid, 10**9, 50),
        "profiles_by_state_page": lambda: consent.profiles_by_state_page(
            db, organization_id=None, state="unspecified", after_id=10**9, limit=50
        ),
        "profiles_by_state_page_org": lambda: consent.profiles_by_state_page(
            db, organization_id=1, state=None, after_id=None, limit=50
        ),
        # The multi-tenant platform list: the caller's own, in the personal workspace.
        "profiles_by_state_page_own_tenant": lambda: consent.profiles_by_state_page(
            db,
            organization_id=None,
            owner_user_id=uid,
            tenant_scoped=True,
            state=None,
            after_id=None,
            limit=50,
        ),
        "consent_counts_for_owner": lambda: consent.consent_counts_for_owner(db, uid, None),
        "expired_records_batch": lambda: consent.expired_records_batch(db, _NOW, 200),
        "get_request": lambda: dsr.get_request(db, w["dsr"].uuid, subject_user_id=uid),
        "requests_page": lambda: dsr.requests_page(
            db, organization_id=None, status="received", kind=None, after_id=None, limit=50
        ),
        "requests_page_org": lambda: dsr.requests_page(
            db, organization_id=1, status="received", kind="export", after_id=10**9, limit=50
        ),
        "requests_for_subject_page": lambda: dsr.requests_for_subject_page(db, uid, None, 50),
        "overdue_page": lambda: dsr.overdue_page(
            db, now=_NOW, organization_id=None, after_id=None, limit=50
        ),
        "transition": lambda: dsr.transition(
            db, w["dsr"].id, from_statuses=("received",), values={"status": "in_progress"}
        ),
        "expired_closed_batch": lambda: dsr.expired_closed_batch(db, _NOW, 200),
        "insert_or_get_active": lambda: export.insert_or_get_active(
            db, user_id=uid, scope="account"
        ),
        "get_for_owner": lambda: export.get_for_owner(db, w["export"].uuid, uid),
        "page_for_owner": lambda: export.page_for_owner(db, uid, None, 50),
        "mark_running": lambda: export.mark_running(db, w["export"].id),
        "due_expiry_batch": lambda: export.due_expiry_batch(db, _NOW, 200),
        "stale_running_batch": lambda: export.stale_running_batch(db, _NOW, 200),
        "stale_profiles_batch": lambda: profiles.stale_profiles_batch(db, _NOW, None, 200),
        "profile_ids_linked_speakers": lambda: profiles.profile_ids_linked_speakers(db, pid),
    }


#: Every repository function with a query of its own (``delete_*`` is pinned separately).
_NAMES = [
    "set_profile_consent",
    "set_profile_restricted",
    "latest_for_profile",
    "records_for_profile_page",
    "profiles_by_state_page",
    "profiles_by_state_page_org",
    "profiles_by_state_page_own_tenant",
    "consent_counts_for_owner",
    "expired_records_batch",
    "get_request",
    "requests_page",
    "requests_page_org",
    "requests_for_subject_page",
    "overdue_page",
    "transition",
    "expired_closed_batch",
    "insert_or_get_active",
    "get_for_owner",
    "page_for_owner",
    "mark_running",
    "due_expiry_batch",
    "stale_running_batch",
    "stale_profiles_batch",
    "profile_ids_linked_speakers",
]


@pytest.mark.parametrize("name", _NAMES)
def test_no_sequential_scan(db_session, world, name):
    calls = _calls(db_session, world)
    assert set(calls) == set(_NAMES)
    plan = explain_last(db_session, calls[name], forced=True)
    assert_no_seq_scan(plan, _TABLES)


def test_the_retention_delete_uses_the_primary_key_and_sets_the_sweep_switch(db_session, world):
    assert RETENTION_SWEEP_SWITCH in consent._SWEEP_ON
    plan = explain_last(
        db_session, lambda: consent.delete_expired_records(db_session, [1, 2]), forced=True
    )
    assert_no_seq_scan(plan, "voiceprint_consent_record")
    assert (
        db_session.execute(
            text("SELECT current_setting('opentranscribe.consent_retention_sweep', true)")
        ).scalar()
        == "on"
    )
