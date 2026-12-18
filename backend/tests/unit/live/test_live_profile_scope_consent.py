"""A live session's voiceprint scope honours the profile consent layer, as batch does (#1132, L3).

The live scope is the batch matcher's candidates (``get_matchable_profile_ids``) minus profiles with
no usable voiceprint, and the scope query applies the same clause a second time
(``profile_consent_gate.profile_consent_clause``). These tests hold three things: the live scope
of a session follows the consent switch exactly as batch does; the scope query refuses a profile
the layer denies even when the matcher is bypassed; and live and batch never disagree. Needs
Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

import itertools
from datetime import UTC
from datetime import datetime

import pytest

from app.core import privacy_defaults as d
from app.services.access.permission_service import PermissionService
from app.services.live import profile_scope
from app.services.live import profile_scope_queries as queries
from app.services.privacy import policy
from tests.fixtures.privacy_switches import upsert_system_setting
from tests.unit.live.test_live_profile_scope import _profile
from tests.unit.live.test_live_profile_scope import _session
from tests.unit.live.test_live_profile_scope import _uuids

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("privacy_system_settings")]

STATES = ("unspecified", "granted", "withdrawn")


def _require(db, value: bool) -> None:
    upsert_system_setting(db, d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY, "true" if value else "false")


def _one_of_each(db, user):
    return {
        (state, restricted): _profile(
            db,
            user,
            consent_state=state,
            restricted_at=datetime.now(UTC) if restricted else None,
        )
        for state, restricted in itertools.product(STATES, (False, True))
    }


def test_by_default_the_scope_holds_every_unrestricted_profile_whatever_its_consent(
    db_session, normal_user
):
    profiles = _one_of_each(db_session, normal_user)

    scope = profile_scope.scope_for(db_session, _session(db_session, normal_user))

    assert scope is not None
    assert _uuids(scope) == {p.uuid for (_, restricted), p in profiles.items() if not restricted}


def test_with_consent_required_the_scope_holds_only_the_granted_unrestricted_profile(
    db_session, normal_user
):
    profiles = _one_of_each(db_session, normal_user)
    _require(db_session, True)

    scope = profile_scope.scope_for(db_session, _session(db_session, normal_user))

    assert scope is not None
    assert _uuids(scope) == {profiles[("granted", False)].uuid}


def test_a_withdrawal_changes_the_scope_version_so_an_open_session_drops_the_voiceprint(
    db_session, normal_user
):
    from app.services.privacy import consent_record_queries as queries_

    profile = _profile(db_session, normal_user, consent_state="granted")
    _require(db_session, True)
    claims = _session(db_session, normal_user)
    before = profile_scope.scope_for(db_session, claims)
    assert before is not None and _uuids(before) == {profile.uuid}
    pin = profile_scope.ModelPin("wespeaker", "rev-1", "fp32")

    queries_.set_profile_consent(db_session, profile.id, "withdrawn", None)
    after = profile_scope.scope_for(db_session, claims)

    assert after is not None and _uuids(after) == set()
    assert profile_scope.scope_version(after, pin) != profile_scope.scope_version(before, pin)


@pytest.mark.parametrize("required", [False, True])
def test_the_scope_query_applies_the_clause_even_when_the_matcher_is_bypassed(
    db_session, normal_user, required
):
    profiles = _one_of_each(db_session, normal_user)

    rows = queries.profiles_with_voiceprint(
        db_session, {p.id for p in profiles.values()}, consent_required=required
    )

    expected = {
        p.id
        for (state, restricted), p in profiles.items()
        if not restricted and (state == "granted" or not required)
    }
    assert {r.id for r in rows} == expected


@pytest.mark.parametrize("required", [False, True])
def test_live_and_batch_never_disagree(db_session, normal_user, required):
    """Whatever the batch helper keeps, the live scope query keeps, over every state."""
    profiles = _one_of_each(db_session, normal_user)
    ids = [p.id for p in profiles.values()]
    _require(db_session, required)

    batch = set(policy.filter_consented_profiles(db_session, ids))
    live = {
        r.id for r in queries.profiles_with_voiceprint(db_session, ids, consent_required=required)
    }
    matcher = PermissionService.get_matchable_profile_ids(
        db_session, normal_user.id, organization_id=None
    )

    assert live == batch == (matcher & set(ids))
