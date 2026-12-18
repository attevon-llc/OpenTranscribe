"""Audit event vocabulary: event types, outcomes and tenant-scope values.

The member names and values are the audit index's wire format (``event_type`` / ``outcome`` /
``tenant_scope`` keywords already stored in every monthly index and matched by SIEM rules):
never rename or re-value one. The writer is ``auth/audit.py``; the read path is
``auth/audit_query.py``.
"""

from enum import StrEnum

#: ``tenant_scope`` values: whose tenant the RESOURCE belongs to, whatever the actor's role.
TENANT_SCOPE_ORG = "org"
TENANT_SCOPE_PERSONAL = "personal"


class AuditEventType(StrEnum):
    """Audit event types for FedRAMP compliance."""

    # Authentication events
    AUTH_LOGIN_SUCCESS = "auth.login.success"
    AUTH_LOGIN_FAILURE = "auth.login.failure"
    AUTH_LOGOUT = "auth.logout"
    AUTH_LOGOUT_ALL = "auth.logout.all"

    # MFA events
    AUTH_MFA_SETUP = "auth.mfa.setup"
    AUTH_MFA_VERIFY = "auth.mfa.verify"
    AUTH_MFA_DISABLE = "auth.mfa.disable"
    AUTH_MFA_BACKUP_USED = "auth.mfa.backup_used"

    # Password events (event type names, not passwords)
    AUTH_PASSWORD_CHANGE = "auth.password.change"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    AUTH_PASSWORD_RESET_REQUEST = "auth.password.reset_request"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    AUTH_PASSWORD_RESET_COMPLETE = "auth.password.reset_complete"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    AUTH_PASSWORD_EXPIRED = "auth.password.expired"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential

    # Account events
    AUTH_ACCOUNT_LOCKOUT = "auth.account.lockout"
    AUTH_ACCOUNT_UNLOCK = "auth.account.unlock"
    #: Admin clearing the progressive lockout counter (issue #570) — distinct from
    #: AUTH_ACCOUNT_UNLOCK, which also reactivates a disabled account. See
    #: `api/endpoints/admin_accounts.py::admin_reset_lockout_counter`.
    AUTH_LOCKOUT_COUNTER_RESET = "auth.lockout.counter_reset"
    AUTH_ACCOUNT_DISABLED = "auth.account.disabled"
    AUTH_ACCOUNT_EXPIRED = "auth.account.expired"
    # Distinct from AUTH_ACCOUNT_EXPIRED: the AC-2 inactivity sweep declined to
    # deactivate a super_admin candidate (it would have zeroed active
    # super_admins). No account state changed here — see
    # `services/account_lifecycle_service.py`.
    AUTH_ACCOUNT_EXPIRATION_SKIPPED = "auth.account.expiration_skipped"

    # Token events (event type names, not passwords)
    AUTH_TOKEN_REFRESH = "auth.token.refresh"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    AUTH_TOKEN_REVOKE = "auth.token.revoke"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    AUTH_TOKEN_VERIFY = "auth.token.verify"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    #: A refresh token that was already rotated came back; its session was revoked
    #: (RFC 9700 section 4.14.2 reuse detection).
    AUTH_TOKEN_REUSE = "auth.token.reuse"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential

    # Service accounts and their tokens (issue #1393). ``user_id`` is the acting super_admin,
    # ``target_user_id`` the service account; ``details`` carries the token uuid, name, scopes,
    # expiry and limits, never the token or its digest.
    SERVICE_ACCOUNT_CREATE = "admin.service_account.create"
    SERVICE_TOKEN_CREATE = "admin.service_token.create"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    SERVICE_TOKEN_ROTATE = "admin.service_token.rotate"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    SERVICE_TOKEN_REVOKE = "admin.service_token.revoke"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential
    # A service token (issue #1393) whose row exists was refused: bad secret, expired, revoked,
    # owner inactive, a scope it lacks or a route closed to tokens. ``user_id`` is the service
    # account; ``details`` holds the token uuid, the reason, the method and the route template,
    # never the token. Throttled per token; unknown or malformed tokens are not audited.
    SERVICE_TOKEN_REFUSED = "auth.service_token.refused"  # noqa: S105 - audit event name, not a credential  # nosec B105 - audit event name, not a credential

    # Session events
    AUTH_SESSION_CREATED = "auth.session.created"
    AUTH_SESSION_EXPIRED = "auth.session.expired"
    AUTH_SESSION_TERMINATED = "auth.session.terminated"
    AUTH_SESSION_LIMIT_EXCEEDED = "auth.session.limit_exceeded"

    # Administrative events
    ADMIN_USER_CREATE = "admin.user.create"
    ADMIN_USER_UPDATE = "admin.user.update"
    ADMIN_USER_DELETE = "admin.user.delete"
    # A read of an erasure receipt (issue #1353): ids only, never the counts.
    GDPR_RECEIPT_VIEW = "gdpr.receipt.view"
    # A scheduled (delayed) erasure (issue #1105): requested, withdrawn before it ran, and handed
    # to the erasure when its time came. The outcome stays ``admin.user.delete``. ``details``
    # holds the subject type, the actor kind and times: never a name.
    ERASURE_SCHEDULED = "gdpr.erasure.scheduled"
    ERASURE_CANCELLED = "gdpr.erasure.cancelled"
    ERASURE_EXECUTION_STARTED = "gdpr.erasure.execution_started"
    ADMIN_ROLE_CHANGE = "admin.role.change"
    # The organization's owner changed (v468): handed to another admin, or named by the operator.
    # ``details`` holds the previous and new owner's uuids and who acted: never a name.
    ORG_OWNER_CHANGE = "org.owner.change"
    # A departing member's organization content was handed to an administrator (issue #1104).
    # ``details`` holds per-kind counts, the files skipped because a hold covers them and who
    # acted: never a title or a name.
    ORG_CONTENT_TRANSFER = "org.content.transfer"
    ADMIN_SETTINGS_CHANGE = "admin.settings.change"

    # Abuse / DMCA / safe-harbor takedown events
    ADMIN_FILE_QUARANTINE = "admin.file.quarantine"
    ADMIN_FILE_RELEASE = "admin.file.release"
    # Takedown notice records (issue #1254). ``details`` carries ids, the notice type and
    # counts only, never the basis or a reason.
    ADMIN_TAKEDOWN_NOTICE_CREATE = "admin.takedown_notice.create"
    ADMIN_TAKEDOWN_NOTICE_UPDATE = "admin.takedown_notice.update"
    ADMIN_TAKEDOWN_NOTICE_NOTIFY = "admin.takedown_notice.notify"
    ADMIN_TAKEDOWN_NOTICE_EXPORT = "admin.takedown_notice.export"

    # Organization content holds (issue #1276). ``details`` carries the scope, counts, the
    # collection uuid and (on a refusal) the action and who holds the file: never the reason.
    CONTENT_HOLD_PLACE = "content.hold.place"
    CONTENT_HOLD_RELEASE = "content.hold.release"
    CONTENT_HOLD_REFUSED = "content.hold.refused"
    # A new comment on a file under a legal hold: allowed (an annotation, not a change to the
    # preserved content) and recorded. ``details`` carries the comment's uuid and who holds the
    # file: never the comment's text or the hold's reason.
    CONTENT_HOLD_ANNOTATION = "content.hold.annotation"
    # ``content.transcript.edit`` (a transcript edit on a held file, issue #1307) is no longer a
    # member: a held file now refuses edits (``content.hold.refused``), so nothing emits it.
    # Rows written before v0.7.0 keep the string and stay readable; the audit views label it.

    # Privacy controls (issues #1280, #1279). ``org.policy.change``: an organization
    # administrator changed the organization's policy; ``details.fields`` lists the NAMES of the
    # fields changed, never values (custom words can be sensitive). The two purge events delete
    # biometric / inferred data and are written twice, ``details.phase`` ``requested`` then
    # ``completed``, the latter with counts only.
    ORG_POLICY_CHANGE = "org.policy.change"
    PRIVACY_VOICEPRINT_PURGE = "privacy.voiceprints.purge"
    PRIVACY_GENDER_PURGE = "privacy.gender.purge"
    # A voiceprint switch changed and the speaker labels in the search index are being rebuilt
    # (issue #1280). Written when the resync is requested (``details.phase`` ``requested``) and
    # when a scope finishes (``completed``, or ``incomplete`` when some files could not be
    # queued and the scope stays pending), plus ``drift`` when the maintenance scan found
    # indexed labels that disagree with the policy. ``details`` holds the switch, its from/to
    # value, the scope kind and ids, and file COUNTS: never a name or a file id.
    PRIVACY_LABEL_RESYNC = "privacy.labels.resync"
    # A file's voiceprint consent state changed (issue #1356). ``details`` holds the file id, the
    # old and the new state and where the change came from (``upload`` / ``owner``); never a
    # file name. The state is the uploader's recorded claim, not verified consent.
    PRIVACY_FILE_CONSENT_CHANGE = "privacy.file_consent.change"
    # The speaker-provenance re-verify ran (issue #1334, ``python -m
    # app.scripts.reverify_identity_sources``): it re-tested the voice-made stamps the v449
    # upgrade wrote and, when applied, cleared the unfounded ones. ``details.phase`` is
    # ``dry_run`` or ``applied``; ``details`` hold the scope, the counts, the v449 record and the
    # uuids of the speakers cleared: never a name.
    PRIVACY_IDENTITY_REVERIFY = "privacy.identity_source.reverify"
    # Privacy rights (issue #1132). Ids and codes only, never a name, a message or notice text;
    # org-stamped when the record has an organization. A super_admin applied a privacy preset:
    # ``details`` holds the preset name and the KEYS it changed (each value change is also an
    # ``admin.settings.change`` event). The consent, restriction, notice, export, request and
    # profile-delete events are added with the code that writes them (lanes L2-L4), here.
    PRIVACY_PRESET_APPLY = "privacy.preset.apply"
    # Lane L2: a profile's consent was withdrawn (its voiceprints are purged through the purge
    # events), and a profile was restricted or released (Art. 18). ``details``: ids, state, task id.
    PRIVACY_CONSENT_WITHDRAW = "privacy.consent.withdraw"
    PRIVACY_PROFILE_RESTRICT = "privacy.profile.restrict"
    # A speaker profile was deleted, whoever asked (the person, an administrator, or the
    # retention sweep with ``details.reason == "retention"``); ``details.purge_task_id`` names
    # the purge that is the deletion report. Always recorded. Never the profile's name.
    SPEAKER_PROFILE_DELETE = "speaker_profile.delete"
    # Export of a person's data (issues #1132, #796). ``requested`` / ``completed`` / ``downloaded``;
    # ``details`` holds the export scope, its uuid and (completed) the counts and size, never a
    # name or file title. ``user_id`` is who acted, ``target_user_id`` whose data it is.
    PRIVACY_EXPORT_REQUESTED = "privacy.export.requested"
    PRIVACY_EXPORT_COMPLETED = "privacy.export.completed"
    PRIVACY_EXPORT_DOWNLOADED = "privacy.export.downloaded"
    # A data subject request was received, then moved (issue #1132). ``details`` holds the request
    # uuid, its kind and status (and, on a move, the from/to status and the outcome code), never
    # the message or a response note.
    PRIVACY_DSR_RECEIVED = "privacy.dsr.received"
    PRIVACY_DSR_STATUS_CHANGE = "privacy.dsr.status_change"
    # A super_admin set or cleared the operator's text of a consent notice. ``details`` holds the
    # notice key, the action (``set`` / ``clear``), the version and the sha256 of the text now in
    # force; never the text itself.
    PRIVACY_NOTICE_CHANGE = "privacy.notice.change"
    # A person's consent was recorded for a speaker profile. ``details`` holds the profile and
    # record uuids, the purpose, method, lawful basis and the notice key and version; never the
    # profile name or the evidence reference. Org-stamped when the profile has an organization.
    PRIVACY_CONSENT_GRANT = "privacy.consent.grant"

    # An audit-log export, by a platform admin or an organization admin (issue #1277):
    # ``details`` holds the format, the row count and whether it was truncated, never the rows.
    AUDIT_EXPORT = "audit.export"

    # A super_admin operated the voiceprint upgrade (pause, resume, stop, throttle, CSV export).
    # ``details`` holds the action (and the throttle percent or the export kind) only.
    ADMIN_VOICEPRINT_UPGRADE_CONTROL = "admin.voiceprint_upgrade.control"

    # A forced OpenSearch orphan purge that overrode the sweep's ratio guard
    ADMIN_DATA_INTEGRITY_PURGE = "admin.data_integrity.purge"

    # A storage-object orphan sweep (issue #1212): requested, and again on completion
    # with counters only
    ADMIN_DATA_INTEGRITY_STORAGE_PURGE = "admin.data_integrity.storage_purge"

    # A permanent delete refused by services/delete_permissions.py (issue #1103)
    FILE_DELETE_DENIED = "file.delete.denied"

    # The trash (issue #1101). ``details`` carries ids, counts and the trash origin only, never
    # a filename. ``file.purge.requested`` is a person asking for "delete forever" (one file,
    # or ``file.trash.empty`` for a whole trash); ``file.purge`` is the destroy itself, written
    # by the purge task with no person as its actor.
    FILE_TRASH = "file.trash"
    FILE_RESTORE = "file.restore"
    FILE_PURGE_REQUESTED = "file.purge.requested"
    FILE_PURGE = "file.purge"
    TRASH_EMPTY = "file.trash.empty"

    # Prompt sharing events
    PROMPT_SHARE = "prompt.share"
    PROMPT_UNSHARE = "prompt.unshare"
    PROMPT_CLONE = "prompt.clone"

    # RAG chat events (metadata only — message content is NEVER audited)
    CHAT_CONVERSATION_CREATE = "chat.conversation.create"
    CHAT_CONVERSATION_DELETE = "chat.conversation.delete"
    CHAT_MESSAGE_SEND = "chat.message.send"

    # Banner acknowledgment
    AUTH_BANNER_ACKNOWLEDGED = "auth.banner.acknowledged"

    # An administrator acknowledged a versioned legal document (key, version, sha256 in details).
    LEGAL_ACKNOWLEDGED = "legal.acknowledged"
    LEGAL_RECORDS_EXPIRED = "legal.records_expired"
    # The retention sweep removed audit rows older than AUDIT_LOG_RETENTION_DAYS (counts only).
    AUDIT_RECORDS_PRUNED = "audit.records_pruned"

    # A user saved or removed a third-party service credential of their own (issue #1204,
    # the pyannote.ai key). ``details`` names the provider and purpose only, NEVER the key.
    USER_CREDENTIAL_SET = "user.credential.set"
    USER_CREDENTIAL_DELETE = "user.credential.delete"

    # Resource sharing (collections, tags) — see details.resource_type. Distinct from
    # PROMPT_SHARE/UNSHARE above, which predate this and are prompt-specific.
    RESOURCE_SHARE = "resource.share"
    RESOURCE_UNSHARE = "resource.unshare"

    # An organization collection was restricted to, or opened up from, its named people
    # (issue #1275). ``details`` carries the new mode and counts, never the collection name.
    COLLECTION_VISIBILITY_CHANGE = "collection.visibility.change"
    # Files added to or removed from a collection. ``details`` carries counts and at most 100
    # file uuids, never a name.
    COLLECTION_MEMBERSHIP_CHANGE = "collection.membership.change"
    # Content access (issue #1277). High volume, so the three below are recorded only when
    # ``services/content_audit.content_audit_enabled`` says so; governance events
    # (collection visibility and membership, legal holds) are always recorded. ``resource_type`` / ``resource_uuid`` / ``tenant_scope``
    # are top-level typed fields (see ``AuditLogger.log``). NEVER in these events: transcript
    # text, filenames, titles, collection names or hold reasons.
    CONTENT_FILE_VIEW = "content.file.view"
    #: ``details.kind`` = ``stream_url`` | ``download_prepare`` | ``download_stream``
    CONTENT_MEDIA_ACCESS = "content.media.access"
    #: ``details.format``, ``details.surface`` (``transcript`` | ``subtitles`` | ``summary`` |
    #: ``bulk`` | ``chat``) and ``details.file_count``
    CONTENT_EXPORT = "content.export"
    #: A speaker profile (a person's voice identity) was read: ``details.surface`` is ``list`` or
    #: ``occurrences``; a list event carries a ``count`` and at most 100 profile uuids. Opt-in
    #: like the other three (the access log of issue #1132, R10).
    CONTENT_SPEAKER_PROFILE_VIEW = "content.speaker_profile.view"

    # A transcript was revealed past the owner's redaction policy (issue #85), on any read or
    # export surface (services/redaction/reveal_audit.py); ``details`` names the categories.
    TRANSCRIPT_VIEW_UNREDACTED = "transcript.view_unredacted"

    # Group membership (issue #443)
    GROUP_MEMBER_ADD = "group.member.add"
    GROUP_MEMBER_REMOVE = "group.member.remove"
    GROUP_MEMBER_ROLE_CHANGE = "group.member.role_change"

    # Platform-admin reach into tenant data (issue #1122). Content access is the forced
    # TENANCY_MODE=single escape hatch crossing a tenant; metadata access is a platform
    # route (retention preview, quarantine list) returning other tenants' filenames.
    PLATFORM_ADMIN_CONTENT_ACCESS = "platform_admin.content.access"
    PLATFORM_ADMIN_METADATA_ACCESS = "platform_admin.metadata.access"

    # Support-access grants (issue #1122). ``user_id`` is the actor, ``organization_id`` the
    # target tenant and ``target_user_id`` the subject user (personal workspace) or the
    # grantee (decisions). Details carry ids, levels and the route, never content.
    SUPPORT_ACCESS_REQUESTED = "support_access.requested"
    SUPPORT_ACCESS_APPROVED = "support_access.approved"
    SUPPORT_ACCESS_DENIED = "support_access.denied"
    SUPPORT_ACCESS_REVOKED = "support_access.revoked"
    SUPPORT_ACCESS_BREAK_GLASS = "support_access.break_glass"
    SUPPORT_ACCESS_USED = "support_access.used"


class AuditOutcome(StrEnum):
    """Audit event outcomes."""

    SUCCESS = "success"
    FAILURE = "failure"
    PARTIAL = "partial"
