"""Wire contract of the privacy-policy settings layer (issue #1132, plan 5.3).

``GET|PUT /admin/privacy-policy`` (super_admin) return :class:`PrivacyPolicyAdmin`: the three
instance switches as before (``InstancePrivacyPolicy``, so an older screen keeps working) plus
every privacy setting (``settings``), the settings other screens edit (``linked``, read-only here),
the last preset applied (``preset``) and the platform's bounds (``bounds``, empty in core).

The ``settings`` models mirror ``services/privacy/settings_registry.PRIVACY_SETTINGS`` field for
field (schemas may not import services); ``tests/unit/privacy/test_privacy_settings_registry.py`` pins them.

Error bodies (``detail``):

* 422 ``{"code": "invalid_type" | "invalid_choice" | "out_of_range" | "unknown_setting" |
  "conflicting_values", "key": ...}``;
* 409 ``{"code": "bound_by_platform", "key": ..., "reason": ...}``: the platform does not allow it;
* 404 ``{"code": "preset_not_found"}``, 409 ``{"code": "preset_diff_changed"}``: a setting moved
  since the preview; preview again.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StrictBool
from pydantic import StrictInt
from pydantic import model_validator

from app.schemas.privacy import InstancePrivacyPolicy
from app.schemas.privacy import InstancePrivacyPolicyUpdate

PresetName = Literal["self_hosted_default", "us_biometric", "eu_strict"]
SettingValueOut = bool | int | str
#: ``voiceprint_consent_record.lawful_basis`` values (``models/voiceprint_consent_record``).
LawfulBasis = Literal[
    "consent",
    "explicit_consent",
    "contract",
    "legal_obligation",
    "legitimate_interests",
    "employment",
    "other",
]
#: The built-in notice keys (``core/privacy_defaults.PRIVACY_NOTICE_KEYS``).
NoticeKey = Literal[
    "voiceprint-upload-statement", "us-biometric-release", "eu-art9-explicit-consent"
]
ProfileExpiryAction = Literal["erase_voiceprints", "delete_profile"]


class PrivacySettingsOut(BaseModel):
    """Every privacy setting's effective value (after the platform bounds), by wire field.

    One field per ``settings_registry.PRIVACY_SETTINGS`` entry, the key minus ``privacy.``;
    ``tests/unit/privacy/test_privacy_settings_registry.py`` pins the two equal (names, types, choices).
    """

    voiceprint_matching_enabled: bool
    gender_inference_enabled: bool
    voiceprint_upload_consent_required: bool
    profile_consent_required: bool
    profile_sharing_consent_required: bool
    voiceprint_lawful_basis: LawfulBasis
    upload_notice_key: NoticeKey
    profile_notice_key: NoticeKey
    voiceprint_retention_months: int = Field(description="0 = keep; else 1-120.")
    profile_inactivity_expiry_days: int = Field(description="0 = never; else 30-3650.")
    profile_expiry_action: ProfileExpiryAction
    consent_record_retention_days: int = Field(description="0 = keep; else 365-3650.")
    dsr_response_days: int = Field(description="7-90.")
    dsr_log_retention_days: int = Field(description="0 = keep; else 365-3650.")
    export_self_service_enabled: bool
    export_retention_hours: int = Field(description="1-720.")


class PrivacySettingsUpdate(BaseModel):
    """A partial update of the privacy settings: only the fields sent are written.

    Types are strict (``"no"`` or ``0`` is not a switch value); ranges are checked by the
    registry (422 ``out_of_range``) because a 0 is allowed beside a range for some keys.
    """

    model_config = ConfigDict(extra="forbid")

    voiceprint_matching_enabled: StrictBool | None = None
    gender_inference_enabled: StrictBool | None = None
    voiceprint_upload_consent_required: StrictBool | None = None
    profile_consent_required: StrictBool | None = None
    profile_sharing_consent_required: StrictBool | None = None
    voiceprint_lawful_basis: LawfulBasis | None = None
    upload_notice_key: NoticeKey | None = None
    profile_notice_key: NoticeKey | None = None
    voiceprint_retention_months: StrictInt | None = None
    profile_inactivity_expiry_days: StrictInt | None = None
    profile_expiry_action: ProfileExpiryAction | None = None
    consent_record_retention_days: StrictInt | None = None
    dsr_response_days: StrictInt | None = None
    dsr_log_retention_days: StrictInt | None = None
    export_self_service_enabled: StrictBool | None = None
    export_retention_hours: StrictInt | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> PrivacySettingsUpdate:
        if not self.model_fields_set:
            raise ValueError("send at least one setting")
        return self


class LinkedBoolOut(BaseModel):
    """A switch another screen edits."""

    value: bool
    section_id: str | None = Field(description="The settings section that edits it.")


class LinkedIntOut(BaseModel):
    """A number another screen edits (``section_id`` None: environment only, or no editor)."""

    value: int
    section_id: str | None = Field(description="The settings section that edits it.")


class LinkedPrivacySettingsOut(BaseModel):
    """Privacy-relevant settings with their own editor elsewhere, shown read-only here."""

    access_log_enabled: LinkedBoolOut
    self_erasure_enabled: LinkedBoolOut
    self_erasure_grace_days: LinkedIntOut
    org_erasure_delay_hours: LinkedIntOut
    org_member_erasure_delay_hours: LinkedIntOut
    removed_member_grace_days: LinkedIntOut
    files_retention_enabled: LinkedBoolOut
    files_retention_days: LinkedIntOut
    trash_retention_days: LinkedIntOut
    chat_retention_days: LinkedIntOut
    legal_acceptance_retention_days: LinkedIntOut
    audit_log_retention_days: LinkedIntOut


class PresetStateOut(BaseModel):
    """The last preset applied."""

    name: str
    applied_at: str
    changed_since_applied: bool = Field(
        description="True when any key the preset wrote has been changed since."
    )


class SettingBoundOut(BaseModel):
    """A limit the platform puts on one setting (never present in a self-hosted install)."""

    key: str
    minimum: int | None = None
    maximum: int | None = None
    forced: SettingValueOut | None = None
    reason: str = ""


class PrivacyPolicyAdmin(InstancePrivacyPolicy):
    """``GET|PUT /admin/privacy-policy``: the instance switches plus every privacy setting."""

    settings: PrivacySettingsOut
    linked: LinkedPrivacySettingsOut
    preset: PresetStateOut | None = None
    bounds: list[SettingBoundOut] = Field(default_factory=list)


class PrivacyPolicyAdminUpdate(InstancePrivacyPolicyUpdate):
    """``PUT /admin/privacy-policy``: the three switches as before and/or ``settings``.

    A key given both at the top level and in ``settings`` with different values is a 422.
    """

    settings: PrivacySettingsUpdate | None = None


class PresetDiffRow(BaseModel):
    """One key the preset would change."""

    key: str
    current: SettingValueOut | None
    preset: SettingValueOut


class PresetSkipRow(BaseModel):
    """One key the preset cannot write on this deployment, and why (a code)."""

    key: str
    reason: str


class PresetRecommendation(BaseModel):
    """A value the preset recommends but never writes (deletion of primary content)."""

    key: str
    value: SettingValueOut
    section_id: str


class PresetOut(BaseModel):
    """``GET /admin/privacy-policy/presets``: one preset and what applying it would change."""

    name: PresetName
    values: dict[str, SettingValueOut]
    diff: list[PresetDiffRow]
    skipped: list[PresetSkipRow]
    recommendations: list[PresetRecommendation]
    diff_sha256: str = Field(description="Send back as expected_diff_sha256 to apply this diff.")


class PresetApplyRequest(BaseModel):
    """``POST /admin/privacy-policy/presets/{name}/apply``."""

    model_config = ConfigDict(extra="forbid")

    confirm: Literal[True]
    expected_diff_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PresetChangeOut(BaseModel):
    """One key a preset wrote."""

    key: str
    previous: SettingValueOut | None
    value: SettingValueOut


class PresetApplyResult(BaseModel):
    """What the preset wrote, what it skipped, and the policy afterwards."""

    name: PresetName
    changes: list[PresetChangeOut]
    skipped: list[PresetSkipRow]
    policy: PrivacyPolicyAdmin
