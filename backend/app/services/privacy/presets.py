"""Privacy presets: one step from the self-hosted defaults to a jurisdiction's posture (#1132, 5.2).

A preset WRITES values; it is not a mode (plan D9). Applying one writes each listed key once
(audited per key by the route), after the administrator saw the diff (``preview``); afterwards every
key is an ordinary setting and the screen shows "changed since applied" when any differs from what
the preset wrote (``preset_state``).

Presets never switch on automatic deletion of recordings or chats: file and chat retention are
returned as ``recommendations`` only, because bulk deletion of primary content is an operator
decision. Raw voiceprint vectors are never exported, so no preset has an export-vector switch.

The legal references below are the reasons each value was chosen. **Template, not legal advice;
counsel to confirm** for the deployment's own facts.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal

import app.core.constants.audit as audit_constants
import app.core.constants.privacy as privacy_constants
from app.core import privacy_defaults as d
from app.services.privacy import settings_linked as linked
from app.services.privacy import settings_registry as registry
from app.services.privacy.settings_bounds import SettingValue

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.core.request_scope import RequestScope

PresetName = Literal["self_hosted_default", "us_biometric", "eu_strict"]
SELF_HOSTED_DEFAULT: PresetName = "self_hosted_default"
US_BIOMETRIC: PresetName = "us_biometric"
EU_STRICT: PresetName = "eu_strict"


def _defaults() -> dict[str, SettingValue]:
    values: dict[str, SettingValue] = {s.key: s.default for s in registry.PRIVACY_SETTINGS}
    values[audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY] = (
        audit_constants.AUDIT_CONTENT_ACCESS_DEFAULT
    )
    values[privacy_constants.GDPR_SELF_ERASURE_ENABLED_KEY] = (
        privacy_constants.DEFAULT_GDPR_SELF_ERASURE_ENABLED
    )
    return values


#: Every feature on, every control off or permissive: today's behaviour.
_SELF_HOSTED: dict[str, SettingValue] = _defaults()

#: US biometric-privacy laws (Illinois BIPA 740 ILCS 14/15(a)-(b): informed written release before
#: collection, a public retention schedule, destruction when the purpose is satisfied or within 3
#: years of the last interaction; Texas CUBI Bus. & Com. Code 503.001: consent, destruction within
#: a year after the purpose expires; Washington RCW 19.375; CCPA/CPRA Cal. Civ. Code 1798.105
#: deletion right and 1798.130 45-day response). Counsel to confirm.
_US_BIOMETRIC: dict[str, SettingValue] = {
    **_SELF_HOSTED,
    privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY: True,
    d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY: True,
    d.PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED_KEY: True,
    d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY: "consent",
    d.PRIVACY_UPLOAD_NOTICE_KEY_KEY: d.NOTICE_US_BIOMETRIC_RELEASE,
    d.PRIVACY_PROFILE_NOTICE_KEY_KEY: d.NOTICE_US_BIOMETRIC_RELEASE,
    privacy_constants.PRIVACY_VOICEPRINT_RETENTION_MONTHS_KEY: 12,
    # The stricter of CUBI (a year after the purpose ends) and BIPA (3 years after last use).
    d.PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY: 365,
    d.PRIVACY_PROFILE_EXPIRY_ACTION_KEY: d.PROFILE_EXPIRY_ERASE_VOICEPRINTS,
    d.PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY: 1095,
    d.PRIVACY_DSR_RESPONSE_DAYS_KEY: 45,
    d.PRIVACY_DSR_LOG_RETENTION_DAYS_KEY: 1095,
    d.PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY: True,
    d.PRIVACY_EXPORT_RETENTION_HOURS_KEY: 168,
    audit_constants.AUDIT_CONTENT_ACCESS_SETTING_KEY: True,
    privacy_constants.GDPR_SELF_ERASURE_ENABLED_KEY: True,
}

#: GDPR Art. 9(2)(a) explicit consent for biometric data used for unique identification;
#: Art. 7(3) withdrawal as easy as giving; Art. 5(1)(c) minimisation (gender inference off);
#: Art. 5(1)(e) storage limitation; Art. 12(3) one-month response; Art. 15/20 access and
#: portability; Art. 17 erasure. Counsel to confirm.
_EU_STRICT: dict[str, SettingValue] = {
    **_US_BIOMETRIC,
    privacy_constants.PRIVACY_GENDER_INFERENCE_KEY: False,
    d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY: "explicit_consent",
    d.PRIVACY_UPLOAD_NOTICE_KEY_KEY: d.NOTICE_EU_ART9_EXPLICIT_CONSENT,
    d.PRIVACY_PROFILE_NOTICE_KEY_KEY: d.NOTICE_EU_ART9_EXPLICIT_CONSENT,
    d.PRIVACY_PROFILE_EXPIRY_ACTION_KEY: d.PROFILE_EXPIRY_DELETE_PROFILE,
    d.PRIVACY_DSR_RESPONSE_DAYS_KEY: 30,
    d.PRIVACY_EXPORT_RETENTION_HOURS_KEY: 72,
}

PRESETS: dict[PresetName, Mapping[str, SettingValue]] = {
    SELF_HOSTED_DEFAULT: _SELF_HOSTED,
    US_BIOMETRIC: _US_BIOMETRIC,
    EU_STRICT: _EU_STRICT,
}

#: Shown, never written (plan D9): retention of primary content is the operator's decision.
RECOMMENDATIONS: dict[PresetName, tuple[dict[str, Any], ...]] = {
    SELF_HOSTED_DEFAULT: (),
    US_BIOMETRIC: (
        {"key": "files.retention_enabled", "value": True, "section_id": linked.SECTION_DATA},
        {"key": "chat.retention_days", "value": 365, "section_id": linked.SECTION_CHAT},
    ),
    EU_STRICT: (
        {"key": "files.retention_enabled", "value": True, "section_id": linked.SECTION_DATA},
        {"key": "chat.retention_days", "value": 365, "section_id": linked.SECTION_CHAT},
    ),
}


class PresetError(Exception):
    """A preset could not be applied: 404 ``preset_not_found``, 409 ``preset_diff_changed``."""

    def __init__(self, status: int, code: str) -> None:
        """Record the HTTP status and the error code the route answers with."""
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class PresetDiff:
    """What applying a preset would change, and what it cannot."""

    name: PresetName
    values: Mapping[str, SettingValue]
    diff: list[dict[str, Any]]
    skipped: list[dict[str, str]]
    recommendations: tuple[dict[str, Any], ...]
    diff_sha256: str


@dataclass(frozen=True)
class PresetResult:
    """What an apply wrote and what it left alone."""

    name: PresetName
    changes: list[registry.ChangeRecord] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class PresetState:
    """The last preset applied and whether any of its keys moved since."""

    name: str
    applied_at: str
    changed_since_applied: bool


def _sha(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _current_values(db: Session) -> dict[str, SettingValue]:
    values: dict[str, SettingValue] = dict(registry.read_privacy_settings(db).values)
    by_field = linked.read_linked_settings(db)
    for setting in linked.LINKED_SETTINGS:
        if setting.preset_writable:
            values[setting.key] = by_field[setting.field]
    return values


def preview(db: Session, name: str, request: RequestScope | None = None) -> PresetDiff:
    """The diff applying ``name`` would make; :class:`PresetError` 404 for an unknown name."""
    known = next((preset_name for preset_name in PRESETS if preset_name == name), None)
    if known is None:
        raise PresetError(404, "preset_not_found")
    preset = PRESETS[known]
    current = _current_values(db)
    bounds = registry.read_privacy_settings(db).bounds
    diff: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for key, wanted in preset.items():
        link = linked.LINKED_BY_KEY.get(key)
        reason = linked.unavailable_reason(link, request) if link else None
        if reason is None and link is None and registry.bound_forbids(key, wanted, bounds):
            reason = registry.BOUND_BY_PLATFORM
        if reason is not None:
            skipped.append({"key": key, "reason": reason})
        elif current.get(key) != wanted:
            diff.append({"key": key, "current": current.get(key), "preset": wanted})
    return PresetDiff(
        name=known,
        values=preset,
        diff=diff,
        skipped=skipped,
        recommendations=RECOMMENDATIONS[known],
        diff_sha256=_sha({"name": known, "diff": diff, "skipped": skipped}),
    )


def apply(
    db: Session,
    name: str,
    *,
    expected_diff_sha256: str,
    actor_user_id: int,
    request: RequestScope | None = None,
) -> PresetResult:
    """Write the preview's diff, exactly as previewed, and record the preset.

    Raises:
        PresetError: 404 for an unknown name; 409 ``preset_diff_changed`` when the diff is not
            the one the administrator saw (a setting moved since the preview).
    """
    plan = preview(db, name, request)
    if plan.diff_sha256 != expected_diff_sha256:
        raise PresetError(409, "preset_diff_changed")
    privacy_changes = {
        row["key"]: row["preset"] for row in plan.diff if row["key"] in registry.BY_KEY
    }
    changes = registry.write_privacy_settings(db, privacy_changes, actor_user_id=actor_user_id)
    for row in plan.diff:
        if row["key"] in linked.LINKED_BY_KEY:
            linked.write_linked_setting(db, row["key"], bool(row["preset"]))
            changes.append(registry.ChangeRecord(row["key"], row["current"], row["preset"]))
    _record_applied(db, plan.name, [k for k in plan.values if k not in _keys(plan.skipped)])
    return PresetResult(name=plan.name, changes=changes, skipped=plan.skipped)


def _keys(rows: list[dict[str, str]]) -> set[str]:
    return {row["key"] for row in rows}


def _record_applied(db: Session, name: str, keys: list[str]) -> None:
    from app.services.system.system_settings_service import set_setting

    current = _current_values(db)
    record = {
        "name": name,
        "applied_at": datetime.now(UTC).isoformat(),
        "keys": sorted(keys),
        "values_sha256": _sha({k: current.get(k) for k in sorted(keys)}),
    }
    set_setting(db, d.PRIVACY_PRESET_APPLIED_KEY, json.dumps(record, sort_keys=True))


def preset_state(db: Session) -> PresetState | None:
    """The last preset applied, or None (never applied, or an unreadable record)."""
    from app.services.system.system_settings_service import get_setting

    raw = get_setting(db, d.PRIVACY_PRESET_APPLIED_KEY, None)
    if not raw:
        return None
    try:
        record = json.loads(raw)
        name, applied_at, keys = record["name"], record["applied_at"], list(record["keys"])
        stored_sha = record["values_sha256"]
    except (ValueError, KeyError, TypeError):
        return None
    current = _current_values(db)
    now_sha = _sha({k: current.get(k) for k in sorted(keys)})
    return PresetState(
        name=str(name), applied_at=str(applied_at), changed_since_applied=now_sha != stored_sha
    )
