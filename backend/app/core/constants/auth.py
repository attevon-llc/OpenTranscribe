"""Coded defaults and limits of sign-in: auth email, directory sync, session ceiling, login limits."""

# Transactional auth email (password reset / invitation / verification / security
# notice). The transport is DB-backed: a super_admin designates ONE of the shared
# EmailNotificationConfig rows — the same admin-UI-managed, AES-256-GCM-encrypted
# smtp/m365/exchange stack watch-source notifications use — and auth mail goes out
# through it. The designation is a SystemSettings key rather than a column so it
# needs no migration and no restart.
#
# Empty default = nothing is designated, and app/services/auth/email_service.py falls
# back to the SMTP_* env vars. It deliberately does NOT auto-pick a config: those
# rows are created for specific notification purposes, and mailing password resets
# out of an unrelated mailbox leaks the deployment's auth mail through it.
AUTH_EMAIL_CONFIG_SETTING_KEY = "email.auth_config_uuid"
DEFAULT_AUTH_EMAIL_CONFIG_UUID = ""

# The coded default of settings.FRONTEND_URL, restated here because it is a value
# to REJECT rather than to use: it is set in none of the 23 compose files, so a
# deployment that configures mail but not FRONTEND_URL would mail every user a
# credential link pointing at their own machine. email_service refuses to send
# such a link once a real transport exists.
DEFAULT_FRONTEND_URL = "http://localhost:5173"

# Directory reconciliation / deprovisioning (LDAP).
# DB-backed via SystemSettings (admin-UI managed, no beat restart). Coded defaults
# here are the single source of truth — there are NO directory-sync .env vars; the
# directory connection itself reuses the existing LDAP auth config.
# SystemSettings keys: directory_sync.enabled / directory_sync.schedule /
# directory_sync.dry_run / directory_sync.max_disables_per_run /
# directory_sync.last_run_at / directory_sync.last_result.
#
# Defaults are deliberately the timid ones. The sweep DISABLES accounts, so
# shipping it on-by-default would let a first-boot LDAP misconfiguration lock a
# whole deployment out before anyone saw a log line. Enabled=False + dry_run=True
# means an operator must opt in twice — once to run it, once to let it act.
DEFAULT_DIRECTORY_SYNC_ENABLED = False  # opt-in: disables accounts
DEFAULT_DIRECTORY_SYNC_SCHEDULE = "0 4 * * *"  # cron: daily 04:00 UTC, after the backups
DEFAULT_DIRECTORY_SYNC_DRY_RUN = True  # report what WOULD be disabled, change nothing
# Blast radius per pass. A directory that answers "gone" for everyone (wrong
# search_base, wrong group DN) is indistinguishable from mass offboarding, so the
# cap is what stops one bad config from disabling the deployment in a single run.
DEFAULT_DIRECTORY_SYNC_MAX_DISABLES_PER_RUN = 10

# FedRAMP AC-10 concurrent-session ceiling (issue #632). `session_ceiling.
# enforce_session_ceiling` revokes every active session beyond the newest N in one
# UPDATE ... WHERE newest_rank > :limit statement; this bounds the per-call blast radius against a
# large pre-existing backlog (a user who accumulated hundreds of sessions before the
# ceiling became a real invariant). Applied both on the per-login path (login.py) and
# the periodic sweep (session_cap_service.py), the latter with its own, larger cap
# below — a login only ever has to clear its own small overshoot, while the sweep may
# be catching up an entire deployment's backlog in one pass.
SESSION_CAP_EVICTION_BATCH_LIMIT = 50

#: Password sign-in is limited per (client IP, username) at RATE_LIMIT_AUTH_PER_MINUTE;
#: one client IP across all usernames gets this many times that (api/rate_limit.py).
LOGIN_IP_BACKSTOP_MULTIPLIER = 10
SESSION_CAP_SWEEP_MAX_PER_USER = 500

#: ``system_settings`` key of revision v502's record: how many account emails it lower-cased and
#: the account ids of each address held by accounts that differ only in case (audit D9).
EMAIL_CASE_RECORD_KEY = "auth.email_case_normalisation"
