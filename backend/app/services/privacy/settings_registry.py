"""The privacy-policy settings layer: one registry, one reader, one writer (issue #1132, plan 5.1).

Every ``privacy.*`` instance setting is declared once in :data:`PRIVACY_SETTINGS` (key, kind, coded
default, bounds, choices, group) and edited only through ``/api/admin/privacy-policy``. Settings
that already have an editor elsewhere (file and chat retention, self-service erasure, the access
log) are the ``linked`` block (``settings_linked.py``): read here, edited where they always were.

* :func:`read_privacy_settings`: ONE ``SELECT key, value FROM system_settings WHERE key = ANY``,
  parsed with the coded defaults (a malformed value reads as the default), then clamped to the
  platform bounds (``settings_bounds``).
* :func:`validate_update`: wire field names -> ``{key: value}``, or :class:`PrivacySettingError`
  (422 on type, range or choice).
* :func:`check_bounds`: :class:`PrivacySettingError` 409 ``bound_by_platform`` for a value the
  platform does not allow.
* :func:`write_privacy_settings`: writes the changed keys, clears the write backstop and records a
  label resync when the voiceprint switch moved, as ``policy_admin`` always did.

Self-hosted defaults are today's behaviour: every feature on, every new control off or permissive.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal

from sqlalchemy import select

import app.core.constants.privacy as privacy_constants
from app.core import privacy_defaults as d
from app.core.env import parse_bool
from app.models.system_settings import SystemSettings
from app.models.voiceprint_consent_record import LAWFUL_BASES
from app.services.privacy.settings_bounds import PrivacySettingsBounds
from app.services.privacy.settings_bounds import SettingValue
from app.services.privacy.settings_bounds import resolve_bounds

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

Kind = Literal["bool", "int", "enum"]
Group = Literal["voiceprints", "consent", "retention", "requests", "export"]


@dataclass(frozen=True)
class PrivacySetting:
    """One privacy setting edited at ``/admin/privacy-policy``.

    Attributes:
        key: ``SystemSettings`` key.
        field: Wire name (the key without ``privacy.``).
        kind: ``bool``, ``int`` or ``enum``.
        default: The coded default (self-hosted).
        group: Where the admin screen shows it.
        description: Stored with the row.
        minimum: Smallest number (an ``int``), ignoring a 0 that ``allow_zero`` accepts.
        maximum: Largest number (an ``int``).
        allow_zero: 0 (= off / keep) is accepted besides the range.
        choices: The values an ``enum`` accepts.
        restricts_when_true: A switch that restricts when on; forced on if the bounds seam fails.
        org_overridable: An organization may set its own value (none yet; the hosted edition's).
    """

    key: str
    field: str
    kind: Kind
    default: SettingValue
    group: Group
    description: str
    minimum: int | None = None
    maximum: int | None = None
    allow_zero: bool = False
    choices: tuple[str, ...] = ()
    restricts_when_true: bool = False
    org_overridable: bool = False


def _bool(key: str, default: bool, group: Group, description: str, **kw: Any) -> PrivacySetting:
    field = key.removeprefix("privacy.")
    return PrivacySetting(key, field, "bool", default, group, description, **kw)


def _int(
    key: str, default: int, rng: tuple[int, int], group: Group, description: str, **kw: Any
) -> PrivacySetting:
    field = key.removeprefix("privacy.")
    return PrivacySetting(
        key, field, "int", default, group, description, minimum=rng[0], maximum=rng[1], **kw
    )


def _enum(
    key: str, default: str, choices: tuple[str, ...], group: Group, description: str
) -> PrivacySetting:
    field = key.removeprefix("privacy.")
    return PrivacySetting(key, field, "enum", default, group, description, choices=choices)


PRIVACY_SETTINGS: tuple[PrivacySetting, ...] = (
    _bool(
        privacy_constants.PRIVACY_VOICEPRINT_MATCHING_KEY,
        privacy_constants.DEFAULT_PRIVACY_VOICEPRINT_MATCHING_ENABLED,
        "voiceprints",
        "Allow speaker voiceprints to be created and matched",
    ),
    _bool(
        privacy_constants.PRIVACY_GENDER_INFERENCE_KEY,
        privacy_constants.DEFAULT_PRIVACY_GENDER_INFERENCE_ENABLED,
        "voiceprints",
        "Allow speaker gender to be inferred from voice or names",
    ),
    _bool(
        privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY,
        privacy_constants.DEFAULT_PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED,
        "consent",
        "Treat a file as opted out of voice identification unless its uploader recorded consent",
        restricts_when_true=True,
    ),
    _bool(
        d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY,
        d.DEFAULT_PRIVACY_PROFILE_CONSENT_REQUIRED,
        "consent",
        "Match a speaker profile only when a consent is recorded for it",
        restricts_when_true=True,
    ),
    _bool(
        d.PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED_KEY,
        d.DEFAULT_PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED,
        "consent",
        "Match against another user's shared profile only with a profile-sharing consent",
        restricts_when_true=True,
    ),
    _enum(
        d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY,
        d.DEFAULT_PRIVACY_VOICEPRINT_LAWFUL_BASIS,
        LAWFUL_BASES,
        "consent",
        "Lawful basis written on a consent record when none is given",
    ),
    _enum(
        d.PRIVACY_UPLOAD_NOTICE_KEY_KEY,
        d.DEFAULT_PRIVACY_UPLOAD_NOTICE_KEY,
        d.PRIVACY_NOTICE_KEYS,
        "consent",
        "Notice shown with the upload consent",
    ),
    _enum(
        d.PRIVACY_PROFILE_NOTICE_KEY_KEY,
        d.DEFAULT_PRIVACY_PROFILE_NOTICE_KEY,
        d.PRIVACY_NOTICE_KEYS,
        "consent",
        "Notice shown with a speaker profile consent",
    ),
    _int(
        privacy_constants.PRIVACY_VOICEPRINT_RETENTION_MONTHS_KEY,
        privacy_constants.DEFAULT_PRIVACY_VOICEPRINT_RETENTION_MONTHS,
        (0, d.MAX_PRIVACY_VOICEPRINT_RETENTION_MONTHS),
        "retention",
        "Delete file voiceprints of profiles unused for this many months (0 = keep)",
    ),
    _int(
        d.PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY,
        d.DEFAULT_PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS,
        d.PROFILE_INACTIVITY_EXPIRY_DAYS_RANGE,
        "retention",
        "Expire a speaker profile unused for this many days (0 = never)",
        allow_zero=True,
    ),
    _enum(
        d.PRIVACY_PROFILE_EXPIRY_ACTION_KEY,
        d.DEFAULT_PRIVACY_PROFILE_EXPIRY_ACTION,
        d.PROFILE_EXPIRY_ACTIONS,
        "retention",
        "What expiry does to a speaker profile",
    ),
    _int(
        d.PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY,
        d.DEFAULT_PRIVACY_CONSENT_RECORD_RETENTION_DAYS,
        d.CONSENT_RECORD_RETENTION_DAYS_RANGE,
        "retention",
        "Keep a consent record this many days after its subject is deleted (0 = keep)",
        allow_zero=True,
    ),
    _int(
        d.PRIVACY_DSR_RESPONSE_DAYS_KEY,
        d.DEFAULT_PRIVACY_DSR_RESPONSE_DAYS,
        d.DSR_RESPONSE_DAYS_RANGE,
        "requests",
        "Days to answer a data subject request",
    ),
    _int(
        d.PRIVACY_DSR_LOG_RETENTION_DAYS_KEY,
        d.DEFAULT_PRIVACY_DSR_LOG_RETENTION_DAYS,
        d.DSR_LOG_RETENTION_DAYS_RANGE,
        "requests",
        "Keep a closed data subject request this many days (0 = keep)",
        allow_zero=True,
    ),
    _bool(
        d.PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY,
        d.DEFAULT_PRIVACY_EXPORT_SELF_SERVICE_ENABLED,
        "export",
        "Let a person export their own data",
    ),
    _int(
        d.PRIVACY_EXPORT_RETENTION_HOURS_KEY,
        d.DEFAULT_PRIVACY_EXPORT_RETENTION_HOURS,
        d.EXPORT_RETENTION_HOURS_RANGE,
        "export",
        "Hours an export archive can be downloaded",
    ),
)

BY_KEY: dict[str, PrivacySetting] = {s.key: s for s in PRIVACY_SETTINGS}
BY_FIELD: dict[str, PrivacySetting] = {s.field: s for s in PRIVACY_SETTINGS}
RESTRICTING_KEYS: tuple[str, ...] = tuple(s.key for s in PRIVACY_SETTINGS if s.restricts_when_true)


class PrivacySettingError(Exception):
    """A value refused: ``status`` 422 (invalid) or 409 (``bound_by_platform``)."""

    def __init__(self, status: int, code: str, key: str, reason: str = "") -> None:
        """Record the status, the code, the setting key and the platform's reason code."""
        super().__init__(f"{code}: {key}")
        self.status = status
        self.code = code
        self.key = key
        self.reason = reason

    def detail(self) -> dict[str, str]:
        """The response body's ``detail``: codes and key names only."""
        body = {"code": self.code, "key": self.key}
        if self.reason:
            body["reason"] = self.reason
        return body


@dataclass(frozen=True)
class PrivacySettings:
    """Every privacy setting's effective value, and the bounds that applied."""

    values: Mapping[str, SettingValue]
    bounds: PrivacySettingsBounds

    def get(self, key: str) -> SettingValue:
        """The value of ``key`` (a registry key)."""
        return self.values[key]


@dataclass(frozen=True)
class ChangeRecord:
    """One written key: the audit event's ``details`` (never notice text)."""

    key: str
    old: SettingValue | None
    new: SettingValue

    def as_details(self) -> dict[str, Any]:
        """``{"setting", "from", "to"}``, the shape ``admin.settings.change`` always carried."""
        return {"setting": self.key, "from": self.old, "to": self.new}


def parse_value(setting: PrivacySetting, raw: str | None) -> SettingValue:
    """A stored string as the setting's value; anything unusable reads as the default."""
    if raw is None:
        return setting.default
    if setting.kind == "bool":
        return parse_bool(raw, bool(setting.default))
    if setting.kind == "enum":
        value = raw.strip()
        return value if value in setting.choices else setting.default
    try:
        number = int(raw.strip())
    except (TypeError, ValueError):
        return setting.default
    return number if _in_range(setting, number) else setting.default


def _in_range(setting: PrivacySetting, number: int) -> bool:
    if setting.allow_zero and number == 0:
        return True
    low = setting.minimum if setting.minimum is not None else number
    high = setting.maximum if setting.maximum is not None else number
    return low <= number <= high


def _clamp(setting: PrivacySetting, value: SettingValue, bounds: PrivacySettingsBounds) -> Any:
    bound = bounds.by_key.get(setting.key)
    if bound is None:
        return value
    if bound.forced is not None:
        return bound.forced
    if setting.kind == "int" and isinstance(value, int):
        if bound.minimum is not None and value < bound.minimum:
            return bound.minimum
        if bound.maximum is not None and value > bound.maximum:
            return bound.maximum
    return value


def read_privacy_settings(db: Session, organization_id: int | None = None) -> PrivacySettings:
    """Every privacy setting, one query, parsed with the coded defaults and clamped to bounds."""
    rows = db.execute(
        select(SystemSettings.key, SystemSettings.value).where(SystemSettings.key.in_(list(BY_KEY)))
    ).all()
    stored = {str(k): (None if v is None else str(v)) for k, v in rows}
    bounds = resolve_bounds(db, organization_id, restricting_keys=RESTRICTING_KEYS)
    values = {s.key: _clamp(s, parse_value(s, stored.get(s.key)), bounds) for s in PRIVACY_SETTINGS}
    return PrivacySettings(values=values, bounds=bounds)


def validate_update(changes: Mapping[str, Any]) -> dict[str, SettingValue]:
    """Wire fields -> ``{key: value}``; :class:`PrivacySettingError` (422) on any bad value."""
    out: dict[str, SettingValue] = {}
    for field, value in changes.items():
        setting = BY_FIELD.get(field)
        if setting is None:
            raise PrivacySettingError(422, "unknown_setting", field)
        out[setting.key] = validate_value(setting, value)
    return out


def validate_value(setting: PrivacySetting, value: Any) -> SettingValue:
    """``value`` if it is valid for ``setting``, else :class:`PrivacySettingError` (422)."""
    if setting.kind == "bool":
        if not isinstance(value, bool):
            raise PrivacySettingError(422, "invalid_type", setting.key)
        return value
    if setting.kind == "enum":
        if not isinstance(value, str) or value not in setting.choices:
            raise PrivacySettingError(422, "invalid_choice", setting.key)
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise PrivacySettingError(422, "invalid_type", setting.key)
    if not _in_range(setting, value):
        raise PrivacySettingError(422, "out_of_range", setting.key)
    return value


#: The refusal code of a value the platform's bounds forbid.
BOUND_BY_PLATFORM = "bound_by_platform"


def bound_forbids(key: str, value: SettingValue, bounds: PrivacySettingsBounds) -> bool:
    """Whether the platform's bound on ``key`` forbids ``value`` (a key with no bound: never)."""
    bound = bounds.by_key.get(key)
    if bound is None:
        return False
    forced_off = bound.forced is not None and value != bound.forced
    too_low = isinstance(value, int) and bound.minimum is not None and value < bound.minimum
    too_high = isinstance(value, int) and bound.maximum is not None and value > bound.maximum
    return forced_off or too_low or too_high


def check_bounds(changes: Mapping[str, SettingValue], bounds: PrivacySettingsBounds) -> None:
    """:class:`PrivacySettingError` 409 ``bound_by_platform`` for a value the platform forbids."""
    for key, value in changes.items():
        if bound_forbids(key, value, bounds):
            raise PrivacySettingError(409, BOUND_BY_PLATFORM, key, bounds.by_key[key].reason)


def write_privacy_settings(
    db: Session, changes: Mapping[str, SettingValue], *, actor_user_id: int | None
) -> list[ChangeRecord]:
    """Write the keys whose value differs; returns one record per change.

    Callers validated ``changes`` (:func:`validate_update`) and checked the bounds. Each key is
    written through ``system_settings_service.set_setting`` (an upsert; it commits). A changed
    voiceprint switch records a label resync of the whole instance.
    """
    from app.services.privacy.label_reindex import ResyncScope
    from app.services.privacy.label_reindex import request_label_resync
    from app.services.privacy.policy import clear_write_backstop_cache
    from app.services.system.system_settings_service import set_setting

    current = read_privacy_settings(db)
    records: list[ChangeRecord] = []
    for key, value in changes.items():
        old = current.get(key)
        if old == value:
            continue
        set_setting(db, key, value, BY_KEY[key].description)
        records.append(ChangeRecord(key, old, value))
    clear_write_backstop_cache()
    for record in records:
        if record.key == privacy_constants.PRIVACY_VOICEPRINT_MATCHING_KEY:
            request_label_resync(
                db,
                ResyncScope("instance"),
                actor_user_id=actor_user_id,
                switch=record.key,
                from_value=bool(record.old),
                to_value=bool(record.new),
            )
    return records
