"""The privacy settings registry: defaults, parsing, validation, one read, one writer (#1132).

No database: the reader is given a stand-in session that records its statements, and the writer's
three collaborators (``set_setting``, the backstop cache, the label resync) are replaced, so what is
checked is this module's own logic and the number of queries it issues.
"""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import pytest

import app.core.constants.privacy as privacy_constants
from app.core import privacy_defaults as d
from app.models.voiceprint_consent_record import LAWFUL_BASES
from app.schemas import privacy_settings as wire
from app.services.privacy import settings_registry as registry
from app.services.privacy.settings_bounds import reset_privacy_settings_bounds_resolver

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("privacy_system_settings")]


class _Rows:
    def __init__(self, rows: list[tuple[str, str | None]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, str | None]]:
        return self._rows


class FakeSession:
    """Answers the registry's one SELECT with the rows given; counts statements.

    Use :meth:`as_session` where a ``Session`` is expected: the registry calls only ``execute``.
    """

    def __init__(self, stored: dict[str, str | None] | None = None) -> None:
        self.stored = stored or {}
        self.statements: list[Any] = []

    def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> _Rows:
        self.statements.append(stmt)
        return _Rows(list(self.stored.items()))

    def as_session(self) -> Session:
        return cast("Session", self)


@pytest.fixture(autouse=True)
def _community_bounds():
    reset_privacy_settings_bounds_resolver()
    yield
    reset_privacy_settings_bounds_resolver()


# --- the registry's shape -----------------------------------------------------------------


def test_every_key_is_privacy_scoped_unique_and_its_field_is_the_key_without_the_prefix():
    keys = [s.key for s in registry.PRIVACY_SETTINGS]
    assert len(keys) == len(set(keys)) == 16
    for setting in registry.PRIVACY_SETTINGS:
        assert setting.key.startswith("privacy.")
        assert setting.field == setting.key.removeprefix("privacy.")
        assert setting.org_overridable is False


def test_self_hosted_defaults_are_todays_behaviour_every_feature_on_every_control_off():
    values = registry.read_privacy_settings(FakeSession().as_session()).values
    assert values[privacy_constants.PRIVACY_VOICEPRINT_MATCHING_KEY] is True
    assert values[privacy_constants.PRIVACY_GENDER_INFERENCE_KEY] is True
    assert values[d.PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY] is True
    for key in (
        privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY,
        d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY,
        d.PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED_KEY,
    ):
        assert values[key] is False, key
    for key in (
        privacy_constants.PRIVACY_VOICEPRINT_RETENTION_MONTHS_KEY,
        d.PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY,
        d.PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY,
        d.PRIVACY_DSR_LOG_RETENTION_DAYS_KEY,
    ):
        assert values[key] == 0, key
    assert values[d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY] == "consent"
    assert values[d.PRIVACY_UPLOAD_NOTICE_KEY_KEY] == d.NOTICE_UPLOAD_STATEMENT
    assert values[d.PRIVACY_DSR_RESPONSE_DAYS_KEY] == 30
    assert values[d.PRIVACY_EXPORT_RETENTION_HOURS_KEY] == 168


def test_the_restricting_switches_are_exactly_the_consent_requirements():
    assert set(registry.RESTRICTING_KEYS) == {
        privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY,
        d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY,
        d.PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED_KEY,
    }


def _literal_values(annotation: Any) -> tuple[str, ...]:
    args = [a for a in typing.get_args(annotation) if a is not type(None)]
    if len(args) == 1 and typing.get_origin(args[0]) is typing.Literal:
        return typing.get_args(args[0])
    return typing.get_args(annotation)


def test_the_wire_models_mirror_the_registry_field_for_field():
    fields = {s.field for s in registry.PRIVACY_SETTINGS}
    assert set(wire.PrivacySettingsOut.model_fields) == fields
    assert set(wire.PrivacySettingsUpdate.model_fields) == fields
    for setting in registry.PRIVACY_SETTINGS:
        out = wire.PrivacySettingsOut.model_fields[setting.field].annotation
        if setting.kind == "enum":
            assert _literal_values(out) == setting.choices, setting.field
        else:
            assert out is (bool if setting.kind == "bool" else int), setting.field


def test_the_wire_vocabularies_equal_their_sources():
    assert typing.get_args(wire.LawfulBasis) == LAWFUL_BASES
    assert typing.get_args(wire.NoticeKey) == d.PRIVACY_NOTICE_KEYS
    assert typing.get_args(wire.ProfileExpiryAction) == d.PROFILE_EXPIRY_ACTIONS


# --- reading -------------------------------------------------------------------------------


def test_reading_every_setting_is_one_query():
    db = FakeSession({privacy_constants.PRIVACY_GENDER_INFERENCE_KEY: "false"})
    values = registry.read_privacy_settings(db.as_session()).values
    assert len(db.statements) == 1
    assert values[privacy_constants.PRIVACY_GENDER_INFERENCE_KEY] is False


@pytest.mark.parametrize(
    ("key", "raw", "expected"),
    [
        (d.PRIVACY_DSR_RESPONSE_DAYS_KEY, "45", 45),
        (d.PRIVACY_DSR_RESPONSE_DAYS_KEY, "not a number", 30),
        (d.PRIVACY_DSR_RESPONSE_DAYS_KEY, "5", 30),  # below 7: the default, never a clamp
        (d.PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY, "0", 0),
        (d.PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY, "10", 0),  # between 0 and 30
        (d.PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY, "365", 365),
        (d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY, "explicit_consent", "explicit_consent"),
        (d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY, "whatever", "consent"),
        (d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY, "true", True),
        (d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY, None, False),
    ],
)
def test_a_stored_value_is_parsed_and_an_unusable_one_reads_as_the_default(key, raw, expected):
    assert registry.parse_value(registry.BY_KEY[key], raw) == expected


# --- validating ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"profile_consent_required": "true"}, "invalid_type"),
        ({"profile_consent_required": 1}, "invalid_type"),
        ({"dsr_response_days": True}, "invalid_type"),
        ({"dsr_response_days": "30"}, "invalid_type"),
        ({"dsr_response_days": 6}, "out_of_range"),
        ({"dsr_response_days": 91}, "out_of_range"),
        ({"consent_record_retention_days": 100}, "out_of_range"),
        ({"voiceprint_lawful_basis": "vibes"}, "invalid_choice"),
        ({"no_such_setting": True}, "unknown_setting"),
    ],
)
def test_an_invalid_value_is_a_422_naming_the_key(fields, code):
    with pytest.raises(registry.PrivacySettingError) as caught:
        registry.validate_update(fields)
    assert caught.value.status == 422
    assert caught.value.code == code


def test_valid_values_map_to_their_keys_and_zero_is_off_where_allowed():
    assert registry.validate_update(
        {
            "consent_record_retention_days": 0,
            "profile_inactivity_expiry_days": 365,
            "upload_notice_key": d.NOTICE_EU_ART9_EXPLICIT_CONSENT,
            "gender_inference_enabled": False,
        }
    ) == {
        d.PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY: 0,
        d.PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY: 365,
        d.PRIVACY_UPLOAD_NOTICE_KEY_KEY: d.NOTICE_EU_ART9_EXPLICIT_CONSENT,
        privacy_constants.PRIVACY_GENDER_INFERENCE_KEY: False,
    }


# --- writing -------------------------------------------------------------------------------


@pytest.fixture
def writes(monkeypatch) -> dict[str, list[Any]]:
    from app.services.privacy import label_reindex
    from app.services.privacy import policy
    from app.services.system import system_settings_service

    seen: dict[str, list[Any]] = {"set": [], "cleared": [], "resync": []}
    monkeypatch.setattr(
        system_settings_service,
        "set_setting",
        lambda db, key, value, description=None: seen["set"].append((key, value)),
    )
    monkeypatch.setattr(policy, "clear_write_backstop_cache", lambda: seen["cleared"].append(1))
    monkeypatch.setattr(
        label_reindex, "request_label_resync", lambda *a, **kw: seen["resync"].append(kw)
    )
    return seen


def test_only_changed_keys_are_written_and_the_backstop_is_cleared(writes):
    db = FakeSession({privacy_constants.PRIVACY_GENDER_INFERENCE_KEY: "true"})
    records = registry.write_privacy_settings(
        db.as_session(),
        {privacy_constants.PRIVACY_GENDER_INFERENCE_KEY: True, d.PRIVACY_DSR_RESPONSE_DAYS_KEY: 45},
        actor_user_id=7,
    )
    assert writes["set"] == [(d.PRIVACY_DSR_RESPONSE_DAYS_KEY, 45)]
    assert [r.as_details() for r in records] == [
        {"setting": d.PRIVACY_DSR_RESPONSE_DAYS_KEY, "from": 30, "to": 45}
    ]
    assert writes["cleared"] == [1]
    assert writes["resync"] == []


def test_a_changed_voiceprint_switch_records_a_label_resync_by_the_actor(writes):
    registry.write_privacy_settings(
        FakeSession().as_session(),
        {privacy_constants.PRIVACY_VOICEPRINT_MATCHING_KEY: False},
        actor_user_id=7,
    )
    assert len(writes["resync"]) == 1
    resync = writes["resync"][0]
    assert resync["actor_user_id"] == 7
    assert (resync["from_value"], resync["to_value"]) == (True, False)
