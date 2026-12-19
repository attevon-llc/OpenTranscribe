"""The consent gate's and the notices' statements use an index (issue #1132, L3). Needs Postgres.

Each call is captured as it runs, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads one of the large tables sequentially has no
usable index for that query. Run with ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import uuid

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import text

from app.models.speaker import SpeakerProfile
from app.services.live import profile_scope_queries as live_queries
from app.services.privacy import consent_record_queries as consent
from app.services.privacy import profile_consent_gate as gate
from app.services.privacy import profile_consent_queries
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    user = make_user(db_session, "consentplan")
    profile = SpeakerProfile(user_id=user.id, name=f"plan-{uuid.uuid4().hex[:6]}")
    db_session.add(profile)
    db_session.flush()
    consent.insert_record(
        db_session,
        subject_kind="profile",
        speaker_profile_id=profile.id,
        subject_uuid=profile.uuid,
        action="grant",
        purpose="profile_sharing",
        lawful_basis="consent",
        method="subject_self",
        notice_key="voiceprint-upload-statement",
        notice_version="1",
        notice_sha256="a" * 64,
    )
    db_session.flush()
    return profile


@pytest.fixture
def analyzed_profiles(db_session, world):
    """Enough profiles, with statistics, for the planner's own choice to be meaningful.

    On a table of one fresh row every index that can read ``id`` costs the same, so which one
    wins is a tie-break that moved with the other tests' rows (``tests/notes/plan-tests-and-
    access-matrix.md``: the default asserts the planner's choice and needs a seeded, ANALYZEd
    table; ``forced=True`` only proves some index CAN serve).
    """
    db_session.execute(
        text(
            "INSERT INTO speaker_profile (uuid, user_id, name) "
            "SELECT gen_random_uuid(), :uid, 'filler-' || n FROM generate_series(1, 3000) AS n"
        ),
        {"uid": world.user_id},
    )
    db_session.execute(text("ANALYZE speaker_profile"))
    return world


def test_the_candidate_filter_reads_speaker_profile_by_primary_key(db_session, analyzed_profiles):
    world = analyzed_profiles
    plan = explain_last(
        db_session,
        lambda: gate.consented_ids(db_session, [world.id], organization_id=None),
    )

    assert_index_used(plan, "speaker_profile_pkey")
    assert_no_seq_scan(plan, "speaker_profile")


def test_the_single_profile_read_uses_the_primary_key(db_session, analyzed_profiles):
    world = analyzed_profiles
    plan = explain_last(
        db_session, lambda: profile_consent_queries.profile_state(db_session, world.id)
    )

    assert_index_used(plan, "speaker_profile_pkey")


def test_the_live_scope_read_with_the_clause_uses_an_index(db_session, world):
    plan = explain_last(
        db_session,
        lambda: live_queries.profiles_with_voiceprint(
            db_session, [world.id], consent_required=True
        ),
        forced=True,
    )

    assert_index_used(plan)
    assert_no_seq_scan(plan, "speaker_profile")


def test_the_sharing_grant_read_uses_the_profile_record_index(db_session, world):
    plan = explain_last(
        db_session, lambda: gate.sharing_granted_ids(db_session, [world.id]), forced=True
    )

    assert_index_used(plan, "ix_vcr_profile_recorded")
    assert_no_seq_scan(plan, "voiceprint_consent_record")


def test_the_consent_page_filtered_by_owner_uses_an_index(db_session, world):
    plan = explain_last(
        db_session,
        lambda: consent.profiles_by_state_page(
            db_session,
            organization_id=None,
            owner_user_id=world.user_id,
            state=None,
            after_id=None,
            limit=50,
        ),
        forced=True,
    )

    assert_no_seq_scan(plan, "speaker_profile")
