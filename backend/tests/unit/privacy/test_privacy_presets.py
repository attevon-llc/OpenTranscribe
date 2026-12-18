"""Privacy presets: the values each one writes, the diff, what it skips, and the stale-diff 409.

The preset table is the plan's (``docs/design/1132_privacy_controls_plan.md`` 5.2) as confirmed by
the owner on 2026-12-09. No database: the current values and the writers are replaced, so what is
checked is what the preset logic decides from them.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING
from typing import Any
from typing import cast
from typing import get_args

import pytest

import app.core.constants.audit as audit_constants
import app.core.constants.privacy as privacy_constants
from app.core import privacy_defaults as d
from app.core.capabilities import COMMUNITY_CAPABILITIES
from app.core.capabilities import reset_capability_resolver
from app.core.capabilities import set_capability_resolver
from app.schemas import privacy_settings as wire
from app.services.privacy import presets
from app.services.privacy import settings_linked as linked
from app.services.privacy import settings_registry as registry
from app.services.privacy.settings_bounds import PrivacySettingsBounds
from app.services.privacy.settings_bounds import SettingBound
from app.services.privacy.settings_bounds import reset_privacy_settings_bounds_resolver
from app.services.system import system_settings_service

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.unit

_DB = cast("Session", object())


@pytest.fixture(autouse=True)
def world(monkeypatch) -> Iterator[dict[str, Any]]:
    """Self-hosted values in place of the database; every write recorded instead of made."""
    state: dict[str, Any] = {"values": dict(presets.PRESETS[presets.SELF_HOSTED_DEFAULT])}
    state["writes"] = []
    state["linked_writes"] = []

    def read(db, organization_id=None):
        privacy = {k: v for k, v in state["values"].items() if k in registry.BY_KEY}
        return registry.PrivacySettings(values=privacy, bounds=state.get("bounds", _NO_BOUNDS))

    def set_setting(db, key, value, description=None):
        state["writes"].append((key, value))
        state["values"][key] = value

    monkeypatch.setattr(registry, "read_privacy_settings", read)
    monkeypatch.setattr(presets, "_current_values", lambda db: dict(state["values"]))
    monkeypatch.setattr(system_settings_service, "set_setting", set_setting)
    monkeypatch.setattr(
        linked,
        "write_linked_setting",
        lambda db, key, value: (
            state["linked_writes"].append((key, value)),
            state["values"].__setitem__(key, value),
        ),
    )
    from app.services.privacy import policy

    monkeypatch.setattr(policy, "clear_write_backstop_cache", lambda: None)
    reset_capability_resolver()
    reset_privacy_settings_bounds_resolver()
    yield state
    reset_capability_resolver()
    reset_privacy_settings_bounds_resolver()


_NO_BOUNDS = PrivacySettingsBounds()


# --- the table -----------------------------------------------------------------------------


def test_the_preset_names_equal_the_wire_vocabulary():
    assert tuple(presets.PRESETS) == get_args(wire.PresetName)
    assert tuple(presets.PRESETS) == get_args(presets.PresetName)


def test_every_preset_value_is_valid_for_its_setting_and_names_a_known_key():
    writable_linked = {s.key for s in linked.LINKED_SETTINGS if s.preset_writable}
    assert len(presets.PRESETS) == 3
    assert writable_linked == {
        audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY,
        privacy_constants.GDPR_SELF_ERASURE_ENABLED_KEY,
    }
    for name, values in presets.PRESETS.items():
        assert set(values) == set(registry.BY_KEY) | writable_linked, name
        for key, value in values.items():
            if key in registry.BY_KEY:
                assert registry.validate_value(registry.BY_KEY[key], value) == value


def test_no_preset_writes_deletion_of_recordings_or_chats():
    for values in presets.PRESETS.values():
        assert not {"files.retention_enabled", "files.retention_days", "chat.retention_days"} & set(
            values
        )
    assert {r["key"] for r in presets.RECOMMENDATIONS[presets.EU_STRICT]} == {
        "files.retention_enabled",
        "chat.retention_days",
    }


def test_the_self_hosted_default_is_every_feature_on_every_control_off():
    values = presets.PRESETS[presets.SELF_HOSTED_DEFAULT]
    assert values == {
        **{s.key: s.default for s in registry.PRIVACY_SETTINGS},
        audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY: False,
        privacy_constants.GDPR_SELF_ERASURE_ENABLED_KEY: False,
    }


@pytest.mark.parametrize(
    ("key", "us", "eu"),
    [
        (privacy_constants.PRIVACY_VOICEPRINT_MATCHING_KEY, True, True),
        (privacy_constants.PRIVACY_GENDER_INFERENCE_KEY, True, False),
        (privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY, True, True),
        (d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY, True, True),
        (d.PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED_KEY, True, True),
        (d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY, "consent", "explicit_consent"),
        (d.PRIVACY_UPLOAD_NOTICE_KEY_KEY, "us-biometric-release", "eu-art9-explicit-consent"),
        (d.PRIVACY_PROFILE_NOTICE_KEY_KEY, "us-biometric-release", "eu-art9-explicit-consent"),
        (privacy_constants.PRIVACY_VOICEPRINT_RETENTION_MONTHS_KEY, 12, 12),
        (d.PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY, 365, 365),
        (d.PRIVACY_PROFILE_EXPIRY_ACTION_KEY, "erase_voiceprints", "delete_profile"),
        (d.PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY, 1095, 1095),
        (d.PRIVACY_DSR_RESPONSE_DAYS_KEY, 45, 30),
        (d.PRIVACY_DSR_LOG_RETENTION_DAYS_KEY, 1095, 1095),
        (d.PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY, True, True),
        (d.PRIVACY_EXPORT_RETENTION_HOURS_KEY, 168, 72),
        (audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY, True, True),
        (privacy_constants.GDPR_SELF_ERASURE_ENABLED_KEY, True, True),
    ],
)
def test_the_us_and_eu_presets_carry_the_planned_values(key, us, eu):
    assert presets.PRESETS[presets.US_BIOMETRIC][key] == us
    assert presets.PRESETS[presets.EU_STRICT][key] == eu


# --- preview and apply ---------------------------------------------------------------------


def test_previewing_the_current_preset_shows_no_diff_and_an_unknown_one_is_a_404():
    assert presets.preview(_DB, presets.SELF_HOSTED_DEFAULT).diff == []
    with pytest.raises(presets.PresetError) as caught:
        presets.preview(_DB, "made_up")
    assert (caught.value.status, caught.value.code) == (404, "preset_not_found")


def test_applying_eu_strict_writes_exactly_the_previewed_diff_and_records_it(world):
    plan = presets.preview(_DB, presets.EU_STRICT)
    assert {r["key"] for r in plan.diff} == {
        k
        for k, v in presets.PRESETS[presets.EU_STRICT].items()
        if presets.PRESETS[presets.SELF_HOSTED_DEFAULT][k] != v
    }
    result = presets.apply(
        _DB, presets.EU_STRICT, expected_diff_sha256=plan.diff_sha256, actor_user_id=1
    )
    written = dict(world["writes"])
    assert written[privacy_constants.PRIVACY_GENDER_INFERENCE_KEY] is False
    assert written[d.PRIVACY_PROFILE_EXPIRY_ACTION_KEY] == "delete_profile"
    assert set(world["linked_writes"]) == {
        (audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY, True),
        (privacy_constants.GDPR_SELF_ERASURE_ENABLED_KEY, True),
    }
    assert {ch.key for ch in result.changes} == {r["key"] for r in plan.diff}
    assert d.PRIVACY_PRESET_APPLIED_KEY in written
    assert presets.preview(_DB, presets.EU_STRICT).diff == []


def test_a_diff_that_moved_since_the_preview_is_refused_and_nothing_is_written(world):
    stale = presets.preview(_DB, presets.US_BIOMETRIC).diff_sha256
    world["values"][d.PRIVACY_DSR_RESPONSE_DAYS_KEY] = 60
    with pytest.raises(presets.PresetError) as caught:
        presets.apply(_DB, presets.US_BIOMETRIC, expected_diff_sha256=stale, actor_user_id=1)
    assert (caught.value.status, caught.value.code) == (409, "preset_diff_changed")
    assert world["writes"] == []
    assert world["linked_writes"] == []


def test_a_linked_key_whose_capability_is_off_is_skipped_with_the_reason_never_dropped(world):
    set_capability_resolver(lambda _r: {**COMMUNITY_CAPABILITIES, "audit.content_access": False})
    plan = presets.preview(_DB, presets.US_BIOMETRIC)
    assert {
        "key": audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY,
        "reason": "capability_unavailable",
    } in (plan.skipped)
    assert audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY not in {r["key"] for r in plan.diff}
    presets.apply(_DB, presets.US_BIOMETRIC, expected_diff_sha256=plan.diff_sha256, actor_user_id=1)
    assert (audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY, True) not in world["linked_writes"]


def test_a_value_outside_the_platform_bounds_is_skipped_as_bound_by_platform(world):
    world["bounds"] = PrivacySettingsBounds(
        by_key={d.PRIVACY_EXPORT_RETENTION_HOURS_KEY: SettingBound(minimum=100, reason="tier")}
    )
    plan = presets.preview(_DB, presets.EU_STRICT)  # wants 72 hours
    assert {"key": d.PRIVACY_EXPORT_RETENTION_HOURS_KEY, "reason": "bound_by_platform"} in (
        plan.skipped
    )


def test_changed_since_applied_reads_true_only_after_a_key_moves(world, monkeypatch):
    stored: dict[str, str] = {}
    monkeypatch.setattr(
        system_settings_service,
        "get_setting",
        lambda db, key, default=None: stored.get(key, default),
    )

    def set_setting(db, key, value, description=None):
        stored[key] = value
        world["values"][key] = value

    monkeypatch.setattr(system_settings_service, "set_setting", set_setting)
    assert presets.preset_state(_DB) is None
    plan = presets.preview(_DB, presets.US_BIOMETRIC)
    presets.apply(_DB, presets.US_BIOMETRIC, expected_diff_sha256=plan.diff_sha256, actor_user_id=1)
    state = presets.preset_state(_DB)
    assert state is not None
    assert (state.name, state.changed_since_applied) == (presets.US_BIOMETRIC, False)
    world["values"][d.PRIVACY_DSR_RESPONSE_DAYS_KEY] = 60
    moved = presets.preset_state(_DB)
    assert moved is not None
    assert moved.changed_since_applied is True
