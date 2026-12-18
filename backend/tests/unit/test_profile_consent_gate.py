"""The profile layer of the privacy gate: consent and restriction of a speaker profile (#1132, L3).

Needs Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``): the layer is a clause over
``speaker_profile``, and a gate that is only tested against doubles is not evidence.

What this holds:

* under the DEFAULT settings the layer is a no-op (every profile passes, whatever its state);
* with ``privacy.profile_consent_required`` on, only ``granted`` passes; ``unspecified`` and
  ``withdrawn`` are hidden, and a restricted profile is hidden whatever its consent says;
* the SQL clause and its Python twin agree on every combination;
* the write backstop refuses to write an averaged embedding for a profile the layer denies, and
  the same call writes under the default (the control);
* an unreadable setting or row fails CLOSED;
* the platform's bound can force the switch on.
"""

from __future__ import annotations

import itertools
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from app.core import privacy_defaults as d
from app.models.speaker import SpeakerProfile
from app.services.access.permission_service import PermissionService
from app.services.opensearch_service import profiles as os_profiles
from app.services.privacy import policy
from app.services.privacy import profile_consent_gate as gate
from app.services.privacy.settings_bounds import PrivacySettingsBounds
from app.services.privacy.settings_bounds import SettingBound
from app.services.privacy.settings_bounds import reset_privacy_settings_bounds_resolver
from app.services.privacy.settings_bounds import set_privacy_settings_bounds_resolver
from tests.fixtures.privacy_switches import upsert_system_setting

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("privacy_system_settings")]

STATES = ("unspecified", "granted", "withdrawn")
REQUIRED_KEY = d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY
V4 = [0.01] * 256


@pytest.fixture(autouse=True)
def _clean_state():
    reset_privacy_settings_bounds_resolver()
    yield
    reset_privacy_settings_bounds_resolver()


def _profile(db, user, state="unspecified", *, restricted=False) -> SpeakerProfile:
    profile = SpeakerProfile(
        uuid=uuid_pkg.uuid4(),
        user_id=user.id,
        name=f"P-{uuid_pkg.uuid4().hex[:8]}",
        consent_state=state,
        restricted_at=datetime.now(UTC) if restricted else None,
    )
    db.add(profile)
    db.flush()
    return profile


def _require(db, value: bool) -> None:
    upsert_system_setting(db, REQUIRED_KEY, "true" if value else "false")


@pytest.fixture
def one_of_each(db_session, normal_user) -> dict[tuple[str, bool], SpeakerProfile]:
    """One profile for every (consent state, restricted) combination."""
    return {
        (state, restricted): _profile(db_session, normal_user, state, restricted=restricted)
        for state, restricted in itertools.product(STATES, (False, True))
    }


# --- the default is a no-op --------------------------------------------------------------


def test_with_the_default_settings_the_layer_changes_nothing(db_session, one_of_each):
    """The owner's ruling: self-hosted features stay on, controls are off until switched on."""
    assert gate.profile_consent_required(db_session) is False
    assert d.DEFAULT_PRIVACY_PROFILE_CONSENT_REQUIRED is False
    unrestricted = [p for (_, restricted), p in one_of_each.items() if not restricted]

    kept = policy.filter_consented_profiles(db_session, [p.id for p in unrestricted])

    assert kept == [p.id for p in unrestricted]
    for profile in unrestricted:
        assert policy.assert_profile_embedding_allowed(profile.id, db=db_session) is True
        assert policy.profile_decision(db_session, profile.id).enabled is True


def test_the_default_matcher_returns_every_profile_the_owner_could_see_before(
    db_session, normal_user, one_of_each
):
    own = {p.id for (_, restricted), p in one_of_each.items() if not restricted}

    matchable = PermissionService.get_matchable_profile_ids(
        db_session, normal_user.id, organization_id=None
    )

    assert own <= matchable


# --- the layer, switched on --------------------------------------------------------------


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("restricted", [False, True])
@pytest.mark.parametrize("required", [False, True])
def test_the_clause_and_its_python_twin_agree_on_every_combination(
    db_session, normal_user, state, restricted, required
):
    profile = _profile(db_session, normal_user, state, restricted=restricted)

    in_sql = db_session.execute(
        select(SpeakerProfile.id).where(
            SpeakerProfile.id == profile.id, gate.profile_consent_clause(required)
        )
    ).scalar_one_or_none()

    expected = (not restricted) and (state == "granted" or not required)
    assert (in_sql is not None) is expected
    assert gate.allows(state, profile.restricted_at, required) is expected


def test_required_hides_unspecified_and_withdrawn_and_every_restricted_profile(
    db_session, normal_user, one_of_each
):
    _require(db_session, True)

    kept = set(policy.filter_consented_profiles(db_session, [p.id for p in one_of_each.values()]))

    assert kept == {one_of_each[("granted", False)].id}
    for (state, restricted), profile in one_of_each.items():
        allowed = policy.assert_profile_embedding_allowed(profile.id, db=db_session)
        assert allowed is (state == "granted" and not restricted)


def test_a_restriction_hides_a_profile_even_when_consent_is_not_required(
    db_session, normal_user, one_of_each
):
    _require(db_session, False)

    granted_restricted = one_of_each[("granted", True)]

    assert policy.filter_consented_profiles(db_session, [granted_restricted.id]) == []
    assert policy.assert_profile_embedding_allowed(granted_restricted.id, db=db_session) is False
    decision = policy.profile_decision(db_session, granted_restricted.id)
    assert (decision.enabled, decision.locked_by) == (False, "profile")


def test_the_filter_keeps_input_order_and_ignores_unknown_ids(db_session, normal_user):
    _require(db_session, True)
    a = _profile(db_session, normal_user, "granted")
    b = _profile(db_session, normal_user, "granted")

    assert policy.filter_consented_profiles(db_session, [b.id, 10**9, a.id, b.id]) == [b.id, a.id]
    assert policy.filter_consented_profiles(db_session, []) == []


def test_the_matcher_drops_an_unconsented_profile_but_the_accessible_set_keeps_it(
    db_session, normal_user
):
    """Hidden from matching, not from the person: names and avatars stay visible."""
    _require(db_session, True)
    granted = _profile(db_session, normal_user, "granted")
    unspecified = _profile(db_session, normal_user, "unspecified")

    matchable = PermissionService.get_matchable_profile_ids(
        db_session, normal_user.id, organization_id=None
    )
    visible = PermissionService.get_accessible_profile_ids(
        db_session, normal_user.id, organization_id=None
    )

    assert granted.id in matchable
    assert unspecified.id not in matchable
    assert {granted.id, unspecified.id} <= visible


def test_the_platform_can_force_the_switch_on_over_a_stored_off(db_session, normal_user):
    unspecified = _profile(db_session, normal_user, "unspecified")
    _require(db_session, False)
    assert policy.assert_profile_embedding_allowed(unspecified.id, db=db_session) is True

    set_privacy_settings_bounds_resolver(
        lambda db, org: PrivacySettingsBounds(
            by_key={REQUIRED_KEY: SettingBound(forced=True, reason="platform_policy")}
        )
    )

    assert policy.assert_profile_embedding_allowed(unspecified.id, db=db_session) is False


# --- fail closed -------------------------------------------------------------------------


def test_an_unreadable_setting_reads_as_required(db_session, normal_user, monkeypatch):
    unspecified = _profile(db_session, normal_user, "unspecified")
    granted = _profile(db_session, normal_user, "granted")

    def boom(*a, **k):
        raise RuntimeError("settings unreadable")

    monkeypatch.setattr(gate, "read_privacy_settings", boom)

    assert gate.profile_consent_required(db_session) is True
    assert policy.assert_profile_embedding_allowed(unspecified.id, db=db_session) is False
    assert policy.assert_profile_embedding_allowed(granted.id, db=db_session) is True
    assert policy.filter_consented_profiles(db_session, [unspecified.id, granted.id]) == [
        granted.id
    ]


def test_an_unreadable_profile_row_denies_and_matches_none(db_session, normal_user, monkeypatch):
    profile = _profile(db_session, normal_user, "granted")

    def boom(*a, **k):
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(gate, "isolated", boom)

    assert policy.assert_profile_embedding_allowed(profile.id, db=db_session) is False
    assert policy.filter_consented_profiles(db_session, [profile.id]) == []
    assert gate.sharing_granted_ids(db_session, [profile.id]) == set()


def test_a_profile_that_does_not_exist_is_not_allowed(db_session):
    assert policy.assert_profile_embedding_allowed(10**9, db=db_session) is False


# --- the write backstop ------------------------------------------------------------------


@pytest.fixture
def opensearch(monkeypatch):
    """A recording stand-in for the cluster: the assertion is "was a document written"."""
    from app.services.opensearch_service import client as _client

    fake = MagicMock(name="opensearch")
    monkeypatch.setattr(_client, "opensearch_client", fake)
    monkeypatch.setattr(os_profiles, "ensure_indices_exist", lambda *a, **k: None)
    monkeypatch.setattr(os_profiles.speaker_space, "refuses", lambda *a, **k: False)
    return fake


def _store_both(profile, user):
    kwargs = {
        "profile_id": profile.id,
        "profile_uuid": str(profile.uuid),
        "profile_name": "Ada",
        "embedding": V4,
        "speaker_count": 2,
        "user_id": user.id,
    }
    return (
        os_profiles.store_profile_embedding(**kwargs),
        os_profiles.store_profile_embedding_v4(**kwargs),
    )


@pytest.fixture
def writes(opensearch, privacy_world):
    """The recording cluster, with the policy's short sessions routed to the test's session."""
    return opensearch


@pytest.mark.parametrize("required", [False, True])
def test_no_embedding_is_written_for_a_profile_the_layer_denies(
    db_session, normal_user, writes, required
):
    """The headline criterion: consent absent or withdrawn under a required setting writes nothing."""
    _require(db_session, required)
    unspecified = _profile(db_session, normal_user, "unspecified")
    withdrawn = _profile(db_session, normal_user, "withdrawn")
    granted = _profile(db_session, normal_user, "granted")

    denied_results = [_store_both(p, normal_user) for p in (unspecified, withdrawn)]
    writes_for_denied = writes.index.call_count

    assert (writes_for_denied, denied_results) == (
        (0, [(False, False), (False, False)]) if required else (4, [(True, True), (True, True)])
    )
    assert _store_both(granted, normal_user) == (True, True)  # the control always writes


def test_a_restricted_profile_is_never_written_even_with_consent_not_required(
    db_session, normal_user, writes
):
    _require(db_session, False)
    restricted = _profile(db_session, normal_user, "granted", restricted=True)

    assert _store_both(restricted, normal_user) == (False, False)
    assert writes.index.call_count == 0


# --- sharing -----------------------------------------------------------------------------


def _record(db, profile, action, purpose):
    from app.services.privacy import consent_record_queries as queries

    return queries.insert_record(
        db,
        subject_kind="profile",
        speaker_profile_id=profile.id,
        subject_uuid=profile.uuid,
        action=action,
        purpose=purpose,
        lawful_basis="consent",
        method="admin_recorded",
        notice_key="voiceprint-upload-statement" if action != "withdraw" else None,
        notice_version="1" if action != "withdraw" else None,
        notice_sha256="a" * 64 if action != "withdraw" else None,
    )


def test_a_sharing_grant_counts_until_a_later_withdrawal(db_session, normal_user):
    profile = _profile(db_session, normal_user, "granted")
    other = _profile(db_session, normal_user, "granted")
    _record(db_session, other, "grant", "cross_recording_identification")

    assert gate.sharing_granted_ids(db_session, [profile.id, other.id]) == set()
    _record(db_session, profile, "grant", "profile_sharing")
    assert gate.sharing_granted_ids(db_session, [profile.id, other.id]) == {profile.id}
    _record(db_session, profile, "withdraw", "cross_recording_identification")
    assert gate.sharing_granted_ids(db_session, [profile.id]) == set()
    _record(db_session, profile, "grant", "profile_sharing")
    assert gate.sharing_granted_ids(db_session, [profile.id]) == {profile.id}
    assert gate.sharing_granted_ids(db_session, []) == set()
