"""Coded defaults and limits of the privacy policy layer and GDPR erasure."""

# --- Privacy policy layer (issues #1280, #1279) ------------------------------------------
# Instance layer of the restrict-only privacy policy (``app.services.privacy.policy``).
# Platform (extension resolver), instance, organization and user are ANDed; any layer off
# means off. Defaults are coded here, not in ``.env``: an operator edits them in the admin UI.
#: ``SystemSettings`` key: ``"true"``/``"false"``. May voiceprints exist and be matched at all?
PRIVACY_VOICEPRINT_MATCHING_KEY = "privacy.voiceprint_matching_enabled"
#: ``SystemSettings`` key: ``"true"``/``"false"``. May gender be inferred from voice or names?
PRIVACY_GENDER_INFERENCE_KEY = "privacy.gender_inference_enabled"
#: Both default ON: an upgrade deletes and rewrites nothing and gender inference stays on by
#: default (owner decision 2026-10-25), with a user notice that it can be switched off. It is
#: not result-neutral for a person who had already switched gender detection off: that user
#: layer is the pre-existing setting below, so their stored inferred gender is hidden.
DEFAULT_PRIVACY_VOICEPRINT_MATCHING_ENABLED = True
DEFAULT_PRIVACY_GENDER_INFERENCE_ENABLED = True
#: ``SystemSettings`` key: ``"true"``/``"false"``. When on, a file whose per-file voiceprint
#: consent is not ``granted`` is treated as declined (issue #1356). Default OFF. Turning it on
#: hides voiceprints of existing files (they are ``unspecified``) and deletes nothing.
PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY = "privacy.voiceprint_upload_consent_required"
DEFAULT_PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED = False

#: Self-service account erasure (issue #1354). OFF by default: in an employer-run deployment erasure
#: is the controller's process. The grace period is capped so grace plus retry time stays inside the
#: Art. 12(3) one-month window (``ERASURE_SLA_DAYS`` = 30), because the SLA clock starts at the request.
GDPR_SELF_ERASURE_ENABLED_KEY = "gdpr.self_erasure_enabled"
GDPR_SELF_ERASURE_GRACE_DAYS_KEY = "gdpr.self_erasure_grace_days"
DEFAULT_GDPR_SELF_ERASURE_ENABLED = False
DEFAULT_GDPR_SELF_ERASURE_GRACE_DAYS = 14
MAX_GDPR_SELF_ERASURE_GRACE_DAYS = 21
#: An organization admin's erasure request (issue #1105) waits this long before it runs, so any
#: organization admin can cancel a mistaken or hostile request. Hours, 24-168. Every scheduled
#: erasure is also capped at ``MAX_GDPR_SELF_ERASURE_GRACE_DAYS`` (see
#: ``scheduled_erasure_service.MAX_SCHEDULED_DELAY``): the SLA clock starts at the request.
GDPR_ORG_ERASURE_DELAY_HOURS_KEY = "gdpr.org_erasure_delay_hours"
GDPR_ORG_MEMBER_ERASURE_DELAY_HOURS_KEY = "gdpr.org_member_erasure_delay_hours"
DEFAULT_GDPR_ORG_ERASURE_DELAY_HOURS = 72
MIN_GDPR_ORG_ERASURE_DELAY_HOURS = 24
MAX_GDPR_ORG_ERASURE_DELAY_HOURS = 168
#: Grace period (days) before the PERSONAL files of an account an administrator removed are erased
#: (issue #1104, criterion OD-4). 0 erases at once. Default 14 and cap 21, the self-service grace
#: values, because the Art. 12(3) clock starts at the request (plan 1091 section 11, row "Admin-initiated
#: account deletion grace": "cap it like D1 (default 14, max 21)").
GDPR_REMOVED_MEMBER_GRACE_DAYS_KEY = "gdpr.removed_member_grace_days"
DEFAULT_GDPR_REMOVED_MEMBER_GRACE_DAYS = 14
#: ``UserSetting`` key for the user layer of voiceprint matching. The gender user layer is the
#: existing ``speaker_attribute_gender_detection_enabled``.
PRIVACY_USER_VOICEPRINT_MATCHING_KEY = "privacy_voiceprint_matching_enabled"
PRIVACY_USER_GENDER_DETECTION_KEY = "speaker_attribute_gender_detection_enabled"
#: How long the write backstop (``assert_voiceprint_write_allowed``) trusts a per-scope answer.
#: Entry gates read fresh; only the backstop caches, and the purge task's second pass runs
#: later than this so a write that raced a switch-off is still caught.
PRIVACY_WRITE_BACKSTOP_TTL_SECONDS = 10.0

# Opt-in voiceprint retention (tasks/voiceprint_retention.py). 0 = off; an operator sets e.g. 24.
PRIVACY_VOICEPRINT_RETENTION_MONTHS_KEY = "privacy.voiceprint_retention_months"
DEFAULT_PRIVACY_VOICEPRINT_RETENTION_MONTHS = 0
