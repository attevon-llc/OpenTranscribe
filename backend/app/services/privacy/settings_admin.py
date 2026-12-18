"""What ``/api/admin/privacy-policy`` serves and does (issue #1132, plan 5.3).

The routes in ``api/endpoints/privacy.py`` stay thin: they call one function here and audit what
it returns. Reading builds the whole response (switches, every setting, the linked block, the last
preset, the platform bounds); writing validates, checks the bounds and goes through the registry's
one writer; presets go through ``presets.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

import app.core.constants.privacy as privacy_constants
from app.schemas.privacy_settings import LinkedBoolOut
from app.schemas.privacy_settings import LinkedIntOut
from app.schemas.privacy_settings import LinkedPrivacySettingsOut
from app.schemas.privacy_settings import PresetApplyRequest
from app.schemas.privacy_settings import PresetApplyResult
from app.schemas.privacy_settings import PresetChangeOut
from app.schemas.privacy_settings import PresetDiffRow
from app.schemas.privacy_settings import PresetOut
from app.schemas.privacy_settings import PresetRecommendation
from app.schemas.privacy_settings import PresetSkipRow
from app.schemas.privacy_settings import PresetStateOut
from app.schemas.privacy_settings import PrivacyPolicyAdmin
from app.schemas.privacy_settings import PrivacyPolicyAdminUpdate
from app.schemas.privacy_settings import PrivacySettingsOut
from app.schemas.privacy_settings import SettingBoundOut
from app.services.privacy import presets
from app.services.privacy import settings_linked as linked
from app.services.privacy import settings_registry as registry
from app.services.privacy.settings_bounds import SettingValue

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.core.request_scope import RequestScope

#: The three top-level switches of ``InstancePrivacyPolicyUpdate`` and the keys they write.
_TOP_LEVEL = {
    "voiceprint_matching_enabled": privacy_constants.PRIVACY_VOICEPRINT_MATCHING_KEY,
    "gender_inference_enabled": privacy_constants.PRIVACY_GENDER_INFERENCE_KEY,
    "voiceprint_upload_consent_required": privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY,
}


def read_admin_policy(db: Session) -> PrivacyPolicyAdmin:
    """Everything ``GET /admin/privacy-policy`` returns."""
    current = registry.read_privacy_settings(db)
    by_field = {s.field: current.get(s.key) for s in registry.PRIVACY_SETTINGS}
    linked_values = linked.read_linked_settings(db)
    linked_out: dict[str, LinkedBoolOut | LinkedIntOut] = {}
    for setting in linked.LINKED_SETTINGS:
        value = linked_values[setting.field]
        model = LinkedBoolOut if isinstance(value, bool) else LinkedIntOut
        linked_out[setting.field] = model(value=value, section_id=setting.section_id)
    state = presets.preset_state(db)
    return PrivacyPolicyAdmin(
        voiceprint_matching_enabled=bool(by_field["voiceprint_matching_enabled"]),
        gender_inference_enabled=bool(by_field["gender_inference_enabled"]),
        voiceprint_upload_consent_required=bool(by_field["voiceprint_upload_consent_required"]),
        settings=PrivacySettingsOut.model_validate(by_field),
        linked=LinkedPrivacySettingsOut.model_validate(linked_out),
        preset=(
            None
            if state is None
            else PresetStateOut(
                name=state.name,
                applied_at=state.applied_at,
                changed_since_applied=state.changed_since_applied,
            )
        ),
        bounds=[
            SettingBoundOut(
                key=key, minimum=b.minimum, maximum=b.maximum, forced=b.forced, reason=b.reason
            )
            for key, b in sorted(current.bounds.by_key.items())
        ],
    )


def requested_changes(body: PrivacyPolicyAdminUpdate) -> dict[str, SettingValue]:
    """The ``{key: value}`` a PUT asks for; :class:`registry.PrivacySettingError` 422 if invalid.

    A key sent both at the top level and in ``settings`` must carry one value.
    """
    fields: dict[str, Any] = {}
    if body.settings is not None:
        fields.update(
            {name: getattr(body.settings, name) for name in body.settings.model_fields_set}
        )
    for name in body.model_fields_set & set(_TOP_LEVEL):
        value = getattr(body, name)
        if value is None:
            continue
        if name in fields and fields[name] != value:
            raise registry.PrivacySettingError(422, "conflicting_values", _TOP_LEVEL[name])
        fields[name] = value
    fields = {name: value for name, value in fields.items() if value is not None}
    return registry.validate_update(fields)


def update_admin_policy(
    db: Session, body: PrivacyPolicyAdminUpdate, *, actor_user_id: int
) -> list[registry.ChangeRecord]:
    """Validate, check the platform bounds and write a PUT. Raises ``PrivacySettingError``."""
    changes = requested_changes(body)
    registry.check_bounds(changes, registry.read_privacy_settings(db).bounds)
    return registry.write_privacy_settings(db, changes, actor_user_id=actor_user_id)


def _preset_out(diff: presets.PresetDiff) -> PresetOut:
    return PresetOut(
        name=diff.name,
        values=dict(diff.values),
        diff=[PresetDiffRow(**row) for row in diff.diff],
        skipped=[PresetSkipRow(**row) for row in diff.skipped],
        recommendations=[PresetRecommendation(**row) for row in diff.recommendations],
        diff_sha256=diff.diff_sha256,
    )


def list_presets(db: Session, request: RequestScope | None) -> list[PresetOut]:
    """Every preset with its diff against the current values."""
    return [_preset_out(presets.preview(db, name, request)) for name in presets.PRESETS]


def apply_preset(
    db: Session,
    name: str,
    body: PresetApplyRequest,
    *,
    actor_user_id: int,
    request: RequestScope | None,
) -> PresetApplyResult:
    """Apply a preset exactly as previewed. Raises ``presets.PresetError``."""
    result = presets.apply(
        db,
        name,
        expected_diff_sha256=body.expected_diff_sha256,
        actor_user_id=actor_user_id,
        request=request,
    )
    return PresetApplyResult(
        name=result.name,
        changes=[PresetChangeOut(key=c.key, previous=c.old, value=c.new) for c in result.changes],
        skipped=[PresetSkipRow(**row) for row in result.skipped],
        policy=read_admin_policy(db),
    )
