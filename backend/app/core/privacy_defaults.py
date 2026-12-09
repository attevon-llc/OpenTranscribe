"""Keys, coded defaults and bounds of the privacy-policy settings added by issue #1132.

The registry that reads, validates and writes them is ``services/privacy/settings_registry.py``;
the existing ``privacy.*`` switches stay in ``core/constants.py`` (block "Privacy policy layer").
Every value here is a ``SystemSettings`` row edited at ``/api/admin/privacy-policy``, never an
environment variable. Self-hosted defaults keep every feature on and every new control off or
permissive (owner ruling 2026-12-09); the presets in ``services/privacy/presets.py`` switch them on.

A numeric setting whose ``ALLOW_ZERO`` is true accepts 0 (= off / keep) or a value in its range.
"""

from __future__ import annotations

# --- consent ---------------------------------------------------------------------------------
#: A speaker profile without a ``granted`` consent record is not a matching candidate.
PRIVACY_PROFILE_CONSENT_REQUIRED_KEY = "privacy.profile_consent_required"
DEFAULT_PRIVACY_PROFILE_CONSENT_REQUIRED = False
#: Matching against another user's shared profile needs a ``profile_sharing`` grant on it.
PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED_KEY = "privacy.profile_sharing_consent_required"
DEFAULT_PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED = False
#: The lawful basis written on a consent record when the caller names none.
PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY = "privacy.voiceprint_lawful_basis"
DEFAULT_PRIVACY_VOICEPRINT_LAWFUL_BASIS = "consent"
#: Which notice the upload consent prompt and the profile consent dialog show.
PRIVACY_UPLOAD_NOTICE_KEY_KEY = "privacy.upload_notice_key"
PRIVACY_PROFILE_NOTICE_KEY_KEY = "privacy.profile_notice_key"
#: The built-in notice texts (``backend/app/privacy_templates/``, issue #1132 lane L3).
NOTICE_UPLOAD_STATEMENT = "voiceprint-upload-statement"
NOTICE_US_BIOMETRIC_RELEASE = "us-biometric-release"
NOTICE_EU_ART9_EXPLICIT_CONSENT = "eu-art9-explicit-consent"
PRIVACY_NOTICE_KEYS: tuple[str, ...] = (
    NOTICE_UPLOAD_STATEMENT,
    NOTICE_US_BIOMETRIC_RELEASE,
    NOTICE_EU_ART9_EXPLICIT_CONSENT,
)
DEFAULT_PRIVACY_UPLOAD_NOTICE_KEY = NOTICE_UPLOAD_STATEMENT
DEFAULT_PRIVACY_PROFILE_NOTICE_KEY = NOTICE_UPLOAD_STATEMENT

# --- lifecycle and retention -----------------------------------------------------------------
#: ``privacy.voiceprint_retention_months`` (key and default in ``core/constants.py``): its bounds.
MAX_PRIVACY_VOICEPRINT_RETENTION_MONTHS = 120
#: A profile nobody has interacted with for this many days expires (0 = never).
PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS_KEY = "privacy.profile_inactivity_expiry_days"
DEFAULT_PRIVACY_PROFILE_INACTIVITY_EXPIRY_DAYS = 0
PROFILE_INACTIVITY_EXPIRY_DAYS_RANGE = (30, 3650)
#: What expiry does: purge the profile's voiceprints (name kept) or delete the profile.
PRIVACY_PROFILE_EXPIRY_ACTION_KEY = "privacy.profile_expiry_action"
PROFILE_EXPIRY_ERASE_VOICEPRINTS = "erase_voiceprints"
PROFILE_EXPIRY_DELETE_PROFILE = "delete_profile"
PROFILE_EXPIRY_ACTIONS: tuple[str, ...] = (
    PROFILE_EXPIRY_ERASE_VOICEPRINTS,
    PROFILE_EXPIRY_DELETE_PROFILE,
)
DEFAULT_PRIVACY_PROFILE_EXPIRY_ACTION = PROFILE_EXPIRY_ERASE_VOICEPRINTS
#: Days a consent record is kept after its file or profile is deleted (0 = keep). Read by the
#: database function ``privacy_consent_record_retention_days()`` (v498).
PRIVACY_CONSENT_RECORD_RETENTION_DAYS_KEY = "privacy.consent_record_retention_days"
DEFAULT_PRIVACY_CONSENT_RECORD_RETENTION_DAYS = 0
CONSENT_RECORD_RETENTION_DAYS_RANGE = (365, 3650)

# --- data subject requests and export --------------------------------------------------------
#: Days to answer a request (GDPR Art. 12(3): one month; CCPA: 45 days).
PRIVACY_DSR_RESPONSE_DAYS_KEY = "privacy.dsr_response_days"
DEFAULT_PRIVACY_DSR_RESPONSE_DAYS = 30
DSR_RESPONSE_DAYS_RANGE = (7, 90)
#: Days a closed request stays in the log (0 = keep).
PRIVACY_DSR_LOG_RETENTION_DAYS_KEY = "privacy.dsr_log_retention_days"
DEFAULT_PRIVACY_DSR_LOG_RETENTION_DAYS = 0
DSR_LOG_RETENTION_DAYS_RANGE = (365, 3650)
#: A person may export their own data without an administrator (on: it restricts nothing).
PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY = "privacy.export_self_service_enabled"
DEFAULT_PRIVACY_EXPORT_SELF_SERVICE_ENABLED = True
#: Hours a ready export archive can be downloaded before the sweep removes it.
PRIVACY_EXPORT_RETENTION_HOURS_KEY = "privacy.export_retention_hours"
DEFAULT_PRIVACY_EXPORT_RETENTION_HOURS = 168
EXPORT_RETENTION_HOURS_RANGE = (1, 720)
#: The most bytes one export archive may hold; past it the job fails ``too_large`` rather than
#: ship a truncated archive (issue #796: nothing is silently cut).
PRIVACY_EXPORT_MAX_BYTES = 10 * 1024**3
#: Rows one export page reads and writes at a time, so memory stays bounded however large the
#: account is.
PRIVACY_EXPORT_PAGE_SIZE = 200
#: Files per page (each carries a whole transcript, so the page is smaller).
PRIVACY_EXPORT_FILE_PAGE_SIZE = 25
#: Where export archives live in the media bucket: ``exports/<user uuid>/<export uuid>.zip``.
#: The erasure store ``s3.media.exports`` and the retention sweep depend on this layout.
PRIVACY_EXPORT_OBJECT_PREFIX = "exports/"
#: Lifetime of the presigned download link, in seconds (the archive itself lives until it expires).
PRIVACY_EXPORT_URL_SECONDS = 600
#: The most days a request deadline may be pushed out, once (GDPR Art. 12(3): two further months).
DSR_MAX_EXTENSION_DAYS = 60

#: Object-store key prefix of export archives: ``exports/<user uuid>/<export uuid>.zip`` in the
#: media bucket. The erasure receipt counts and deletes it (``s3.media.exports``); the export
#: writer (lane L4) builds its keys from it.
PRIVACY_EXPORT_OBJECT_PREFIX = "exports/"

# --- presets ---------------------------------------------------------------------------------
#: JSON ``{"name", "applied_at", "values_sha256"}`` of the last preset applied.
PRIVACY_PRESET_APPLIED_KEY = "privacy.preset_applied"
