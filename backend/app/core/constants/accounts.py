"""Coded defaults and limits of accounts: recording preferences, inactivity, service tokens, legal acceptance."""

from app.core.constants.privacy import PRIVACY_WRITE_BACKSTOP_TTL_SECONDS

# Recording settings defaults
DEFAULT_RECORDING_MAX_DURATION = 120  # minutes (2 hours)
DEFAULT_RECORDING_QUALITY = "high"
DEFAULT_RECORDING_AUTO_STOP = True

# Valid recording durations (in minutes)
VALID_RECORDING_DURATIONS = [15, 30, 60, 120, 240, 480]

# Valid recording quality options
VALID_RECORDING_QUALITIES = ["standard", "high", "maximum"]

# Same reasoning as DEFAULT_DIRECTORY_SYNC_MAX_DISABLES_PER_RUN, for the AC-2
# inactivity sweep (account_lifecycle_service.py): ACCOUNT_INACTIVE_DAYS has no
# range validation at the env layer, so a misconfigured 0/negative value would
# otherwise make every account with a recorded login a candidate on the first
# tick. Higher than directory sync's 10 because this is a deployment-wide DAILY
# pass, not a 15-minute LDAP reconciliation tick -- a legitimate first enable on
# an established deployment can easily have more than 10 genuinely stale accounts.
ACCOUNT_INACTIVITY_MAX_DISABLES_PER_RUN = 500

# Legal acceptance records of a deleted account are kept, pseudonymised, for this many days
# after the deletion (v451), then deleted by tasks/legal_retention.py. The database function
# legal_acceptance_retention_days() reads the setting and applies the floor; v451 freezes a copy
# of both numbers and its consistency test asserts they still agree. 0 is not allowed: a value
# below the floor reads as the floor.
LEGAL_ACCEPTANCE_RETENTION_DAYS_KEY = "legal.acceptance_retention_days"
DEFAULT_LEGAL_ACCEPTANCE_RETENTION_DAYS = 2190  # 6 years
MIN_LEGAL_ACCEPTANCE_RETENTION_DAYS = 365

# --- Legal documents required before processing ------------------------------------------
# ``app.legal.processing_gate``. Both are ``SystemSettings`` rows edited in the admin UI
# (Settings -> Legal); the coded defaults below turn the gate OFF, the community default.
#: Comma-separated document keys the owner of a file must have accepted (current text) before
#: any processing of that file starts. Empty = gate off.
LEGAL_PROCESSING_REQUIRED_KEYS_KEY = "legal.processing_required_document_keys"
#: Whose acceptance satisfies the gate: ``"user"`` (the file owner's own), ``"organization"``
#: (an org-scope acceptance for the file's organization) or ``"either"``.
LEGAL_PROCESSING_ACCEPTANCE_SCOPE_KEY = "legal.processing_acceptance_scope"
LEGAL_PROCESSING_ACCEPTANCE_SCOPES = ("user", "organization", "either")
DEFAULT_LEGAL_PROCESSING_ACCEPTANCE_SCOPE = "either"
#: How long a resolved gate configuration is trusted. Same window as the privacy backstop.
LEGAL_PROCESSING_GATE_TTL_SECONDS = PRIVACY_WRITE_BACKSTOP_TTL_SECONDS

# --- Service tokens (issue #1393) -------------------------------------------------------
# Per-token columns and coded limits, not SystemSettings and not env vars. The bounds are
# also CHECK constraints on ``service_token`` (v473).
SERVICE_TOKEN_DEFAULT_TTL_DAYS = 90
SERVICE_TOKEN_MAX_TTL_DAYS = 365
SERVICE_TOKEN_DEFAULT_RATE_PER_MINUTE = 120
SERVICE_TOKEN_MAX_RATE_PER_MINUTE = 6000
SERVICE_TOKEN_DEFAULT_MAX_CONCURRENT_JOBS = 2
SERVICE_TOKEN_MAX_CONCURRENT_JOBS = 50
SERVICE_TOKEN_CONCURRENCY_RETRY_AFTER_SECONDS = 30
SERVICE_TOKEN_LAST_USED_RESOLUTION_SECONDS = 60
SERVICE_TOKEN_REFUSAL_AUDIT_PER_MINUTE = 10
SERVICE_TOKEN_ROTATION_DEFAULT_GRACE_HOURS = 24
SERVICE_TOKEN_ROTATION_MAX_GRACE_HOURS = 168
SERVICE_TOKEN_EXPIRING_SOON_DAYS = 14
