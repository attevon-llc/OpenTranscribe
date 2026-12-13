"""
Pydantic schemas for admin settings
"""

import re
import uuid as uuid_pkg
from typing import TYPE_CHECKING
from typing import Annotated
from typing import Any
from typing import Literal

from pydantic import BaseModel
from pydantic import EmailStr
from pydantic import Field
from pydantic import StringConstraints
from pydantic import field_validator
from pydantic import model_validator

from app.schemas.media_source import normalise_source_address

if TYPE_CHECKING:
    from app.models.media import MediaFile


class RetryConfig(BaseModel):
    """Response schema for retry configuration"""

    max_retries: int
    retry_limit_enabled: bool
    #: Queued or running transcriptions per user before that user's later runs are
    #: queued behind other users' (0 = off).
    fair_share_threshold: int


class RetryConfigUpdate(BaseModel):
    """Schema for updating retry configuration"""

    max_retries: int | None = None
    retry_limit_enabled: bool | None = None
    fair_share_threshold: int | None = None

    @field_validator("fair_share_threshold")
    @classmethod
    def validate_fair_share_threshold(cls, v: int | None) -> int | None:
        if v is not None and (v < 0 or v > 1000):
            raise ValueError("fair_share_threshold must be between 0 and 1000 (0 = off)")
        return v

    @field_validator("max_retries")
    @classmethod
    def validate_max_retries(cls, v: int | None) -> int | None:
        if v is not None and (v < 0 or v > 99):
            raise ValueError("max_retries must be between 0 and 99 (0 = unlimited)")
        return v


class GarbageCleanupConfig(BaseModel):
    """Response schema for garbage cleanup configuration"""

    garbage_cleanup_enabled: bool
    max_word_length: int


class GarbageCleanupConfigUpdate(BaseModel):
    """Schema for updating garbage cleanup configuration"""

    garbage_cleanup_enabled: bool | None = None
    max_word_length: int | None = None

    @field_validator("max_word_length")
    @classmethod
    def validate_max_word_length(cls, v: int | None) -> int | None:
        if v is not None and (v < 20 or v > 200):
            raise ValueError("max_word_length must be between 20 and 200")
        return v


class RetentionConfig(BaseModel):
    """Response schema for file retention configuration"""

    retention_enabled: bool
    retention_days: int
    delete_error_files: bool
    run_time: str
    timezone: str
    last_run: str | None = None
    last_run_deleted: int = 0
    #: Days a deleted file stays in the trash (issue #1101). Retention expiry does not use
    #: the trash: it deletes at ``retention_days``.
    trash_retention_days: int = 30


class RetentionConfigUpdate(BaseModel):
    """Schema for updating file retention configuration"""

    retention_enabled: bool | None = None
    retention_days: int | None = Field(None, ge=1, le=3650)
    delete_error_files: bool | None = None
    run_time: str | None = None
    timezone: str | None = None
    trash_retention_days: int | None = Field(None, ge=1, le=90)

    @field_validator("run_time")
    @classmethod
    def validate_run_time(cls, v: str | None) -> str | None:
        if v is not None:
            if not re.match(r"^\d{2}:\d{2}$", v):
                raise ValueError("run_time must be in HH:MM format")
            hour, minute = map(int, v.split(":"))
            if hour < 0 or hour > 23 or minute < 0 or minute > 59:
                raise ValueError("run_time must be a valid time (00:00–23:59)")
        return v

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, v: str | None) -> str | None:
        if v is not None:
            try:
                import zoneinfo

                zoneinfo.ZoneInfo(v)
            except (KeyError, zoneinfo.ZoneInfoNotFoundError):
                raise ValueError(f"'{v}' is not a valid IANA timezone") from None
        return v


class RetentionPreviewFile(BaseModel):
    """A single file entry in the retention preview response"""

    uuid: str
    title: str
    owner_email: str
    completed_at: str | None
    age_days: int
    size_bytes: int
    status: str


class RetentionPreviewResponse(BaseModel):
    """Response schema for retention preview (dry-run)"""

    file_count: int
    total_size_bytes: int
    files: list[RetentionPreviewFile]


class RetentionRunResponse(BaseModel):
    """Response schema for a manual retention run trigger"""

    task_id: str
    status: str
    message: str


# ---------------------------------------------------------------------------
# Protected Media Sources
# ---------------------------------------------------------------------------


class MediaSource(BaseModel):
    """A protected media source as the API returns it: the password is write-only."""

    id: str = Field(..., description="Unique identifier for this source")
    hostname: str = Field(
        ...,
        min_length=1,
        description="Address: host[:port], or http(s)://host[:port] (default https)",
    )
    provider_type: str = Field(
        default="mediacms", description="Provider plugin type (mediacms, etc.)"
    )
    username: str = Field(default="", description="Default username for this source")
    has_password: bool = Field(
        default=False, description="Whether a password is stored (it is never returned)"
    )
    verify_ssl: bool = Field(default=True, description="Verify SSL certificates")
    label: str = Field(default="", description="Optional display label")

    @model_validator(mode="before")
    @classmethod
    def derive_has_password(cls, data: Any) -> Any:
        """Build the response from a stored record: its password becomes a flag, never a value."""
        if isinstance(data, dict) and "password" in data:
            data = {k: v for k, v in data.items() if k != "password"} | {
                "has_password": bool(data["password"])
            }
        return data

    @field_validator("hostname")
    @classmethod
    def validate_hostname(cls, v: str) -> str:
        return normalise_source_address(v)


class MediaSourceCreate(BaseModel):
    """Schema for creating a new media source."""

    hostname: str = Field(..., min_length=1)
    provider_type: str = Field(default="mediacms")
    username: str = Field(default="")
    password: str = Field(default="")
    verify_ssl: bool = Field(default=True)
    label: str = Field(default="")

    @field_validator("hostname")
    @classmethod
    def validate_hostname(cls, v: str) -> str:
        return normalise_source_address(v)


class MediaSourceUpdate(BaseModel):
    """Schema for updating a media source."""

    hostname: str | None = None
    provider_type: str | None = None
    username: str | None = None
    password: str | None = None
    verify_ssl: bool | None = None
    label: str | None = None

    @field_validator("hostname")
    @classmethod
    def validate_hostname(cls, v: str | None) -> str | None:
        return None if v is None else normalise_source_address(v)


class MediaSourcesList(BaseModel):
    """Response schema for the list of media sources."""

    sources: list[MediaSource]


class CacheConfig(BaseModel):
    """Derived-asset cache configuration and current usage."""

    retention_days: int = Field(
        ..., description="Days before derived assets auto-expire (0 = keep forever)"
    )
    bucket: str
    prefix: str
    object_count: int = Field(..., description="Number of cached derived objects")
    total_bytes: int = Field(..., description="Total size of the derived cache in bytes")


class CacheConfigUpdate(BaseModel):
    """Request to change the derived-cache retention window."""

    retention_days: int = Field(
        ..., ge=0, le=3650, description="Days before derived assets auto-expire (0 = keep forever)"
    )


class CacheClearResponse(BaseModel):
    """Result of a manual derived-cache purge."""

    deleted: int = Field(..., description="Number of derived objects removed")


# ===== Locked-account management (issue #570) =====


class LockedAccount(BaseModel):
    """One entry in the admin locked-accounts listing.

    Enrichment (``user_uuid``/``full_name``/``is_active``/``auth_type``) is a
    single batched query over the page's identifiers, never a per-row lookup.
    An identifier resolving to no account is included with these fields
    ``None`` (J-A3) -- it is the operationally useful half (a stuck integration
    retrying a dead credential looks exactly like this), and it is excluded
    from ``locked_count`` on the wire by virtue of not appearing on a page
    unless ``include_unlocked=true``. These are attacker-supplied strings in
    an admin UI: render as data, never as a link.
    """

    identifier: str
    is_locked: bool
    failed_attempts: int
    lockout_count: int
    locked_until: str | None = None
    first_failed_attempt: str | None = None
    last_failed_attempt: str | None = None
    admin_unlocked_at: str | None = None
    user_uuid: str | None = None
    full_name: str | None = None
    is_active: bool | None = None
    auth_type: str | None = None


class LockedAccountsList(BaseModel):
    """Paginated locked-accounts listing.

    ``lockout_enabled`` is on the response, not implied by an empty list -- the
    deleted ``get_all_locked_accounts`` returned ``[]`` when the feature was
    off, indistinguishable from "nobody is locked". ``store_backend`` reports
    which storage this PROCESS is reading (issue #810's known-real degraded
    state) -- a listing built on the in-memory fallback is that replica's view,
    not the deployment's. ``truncated`` covers a scan that hit its page budget
    without exhausting the keyspace, so "0 locked accounts" from a truncated
    page is never rendered as "all clear". ``malformed_records`` counts the
    records on this page that could not be read: they are skipped (one corrupt
    value used to fail the whole listing with a 500) but never dropped silently
    or shown as unlocked.
    """

    accounts: list[LockedAccount]
    next_cursor: str | None = None
    lockout_enabled: bool
    store_backend: str
    truncated: bool = False
    malformed_records: int = Field(default=0, ge=0)


class LockoutResetResponse(BaseModel):
    """Result of resetting an account's progressive lockout counter."""

    success: bool
    identifier: str
    previous_lockout_count: int
    was_locked: bool
    unlocked: bool


# ===== Abuse / DMCA / safe-harbor takedown =====


class QuarantineRequest(BaseModel):
    """Request to quarantine (take down) a media file for abuse/DMCA."""

    reason: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="Takedown reason (DMCA notice reference, AUP clause, abuse report id).",
    )
    legal_hold: bool = Field(
        True,
        description="Also place a legal-hold on the row + S3 object so it can't be deleted.",
    )
    notice_uuid: uuid_pkg.UUID | None = Field(
        None,
        description="The recorded takedown notice (POST /admin/takedown-notices) this acts on.",
    )
    operator_action_reason: Annotated[
        str | None, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ] = Field(
        None,
        description="Why the operator acted with no notice. Exactly one of this and notice_uuid.",
    )

    @model_validator(mode="after")
    def _a_notice_or_a_stated_reason(self) -> "QuarantineRequest":
        """A takedown cites a recorded notice or states that it had none, never both/neither."""
        if (self.notice_uuid is None) == (self.operator_action_reason is None):
            raise ValueError("give exactly one of notice_uuid or operator_action_reason")
        return self


class ReleaseRequest(BaseModel):
    """Request to release a quarantined media file."""

    clear_legal_hold: bool = Field(True, description="Also lift the legal-hold when releasing.")
    reason: str | None = Field(
        None,
        max_length=2000,
        description=(
            "Why the file is being released. Recorded in the audit log and as the outcome "
            "note on the takedown notice records the release closes."
        ),
    )


class QuarantineNoticeRef(BaseModel):
    """A takedown notice link on a quarantine queue row."""

    notice_uuid: str
    link_uuid: str
    notice_type: str
    status: str


class QuarantinedFile(BaseModel):
    """A file in the admin review list.

    ``is_quarantined`` distinguishes a currently-quarantined row from a
    released-but-still-held one (issue #825) -- both can appear together when
    the list endpoint is queried with ``include_legal_holds=true``.

    Issue #576: the previous shape carried ``user_id`` /
    ``organization_id`` / ``quarantined_by`` as raw integer DB ids. No endpoint in
    the app maps an integer user id back to a person (``UUIDBaseSchema`` strips the
    integer ``id`` from every user-shaped response), so a review queue built on
    those fields could show a takedown reason beside the bare number ``7``. This is
    a breaking wire change to a route with zero frontend callers before this
    change -- the cheapest possible moment to fix it.
    """

    uuid: str
    filename: str | None = None
    title: str | None = None
    owner_uuid: str
    owner_email: str
    organization_uuid: str | None = None
    quarantine_reason: str | None = None
    quarantined_at: str | None = None
    quarantined_by_email: str | None = None
    legal_hold: bool = False
    is_quarantined: bool = True
    # Which authority holds the file, 'platform' or 'organization' (issue #1253).
    takedown_origin: str | None = None
    # The notice records covering this file that are not released (issue #1254).
    notices: list[QuarantineNoticeRef] = Field(default_factory=list)


class QuarantinedFilesList(BaseModel):
    """One keyset page of the takedown review queue, newest takedown first.

    Pass ``next_cursor`` back as ``cursor`` for the next page (``None``: the last).
    """

    files: list[QuarantinedFile]
    limit: int
    next_cursor: str | None = None


class MediaRevocationObject(BaseModel):
    """The quarantine-tag write for one of the file's objects."""

    # `derived` (extracted audio, burned-in video) and `bulk_export` (subtitle ZIP, DOCX/PDF)
    # are cache-bucket copies, deleted on quarantine rather than tagged.
    role: Literal["original", "thumbnail", "playback", "derived", "bulk_export"]
    # `removed`: a cache copy was deleted. `absent`: the object does not exist, so no URL can
    # serve it (not a failure).
    outcome: Literal["applied", "removed", "absent", "failed"]
    # Storage error code of a failure, e.g. `AccessDenied`.
    error_code: str | None = None
    # Storage action that failed, e.g. `s3:PutObjectTagging`.
    failed_action: str | None = None


class MediaRevocation(BaseModel):
    """What a quarantine/release did to the file's already-issued media URLs.

    The database action always happens; this reports the storage plane, which can fail on
    its own (see ``services/media_revocation.py``). ``complete`` is false whenever an issued
    URL may still work after a quarantine, or may still 403 after a release.
    """

    action: Literal["revoke", "restore"]
    complete: bool
    # Why it is incomplete: `tag_write_failed`, `copy_removal_failed` (a cache copy could not
    # be listed or deleted), `enforcement_missing` (nothing makes the tag
    # stop a URL: no MinIO presign identity, or no S3 bucket-policy Deny),
    # `enforcement_unverified` (the bucket policy could not be read, or carries a Deny this
    # code cannot prove covers the app's URLs), `tag_clear_failed`
    # (release). None when complete. Stable codes; new ones may be added.
    reason: str | None = None
    # What enforces the tag (revoke only): `presign_identity`, `bucket_policy`, `none`,
    # `unknown`. None on release or when there was nothing to tag.
    enforcement: Literal["presign_identity", "bucket_policy", "none", "unknown"] | None = None
    # Storage actions the app identity was refused, e.g. `s3:PutObjectTagging`.
    missing_permissions: list[str] = Field(default_factory=list)
    # Revoke only: how long an already-issued URL may keep working when incomplete.
    exposure_seconds: int | None = None
    objects: list[MediaRevocationObject] = Field(default_factory=list)


class QuarantineActionResponse(BaseModel):
    """Result of a quarantine/release action."""

    uuid: str
    is_quarantined: bool
    legal_hold: bool
    status: str
    # Presigned-URL revocation (issue #907). On quarantine, `presign_revoked` is
    # `media_revocation.complete`: every object tagged AND something enforcing the tag, so
    # an already-minted presigned URL now 403s; `presign_tag_cleared` is None. On release,
    # `presign_tag_cleared` is `media_revocation.complete`: the tag is gone from every
    # object (retried 3x; a persistent failure leaves the file released in the DB but its
    # media URLs still 403ing); `presign_revoked` is None.
    presign_revoked: bool | None = None
    presign_tag_cleared: bool | None = None
    # The detail behind those two booleans (additive; older clients ignore it).
    media_revocation: MediaRevocation | None = None
    # Who holds the file after the action; None once nothing holds it (issue #1253).
    takedown_origin: str | None = None

    @classmethod
    def from_action(cls, file: "MediaFile") -> "QuarantineActionResponse":
        """Shape the file ``quarantine_file`` / ``release_file`` returned.

        Both stamp ``media_revocation`` (a ``MediaRevocationReport``) on the instance; its
        ``action`` says which of the two booleans applies, so the admin and org-admin routes
        cannot disagree about it.
        """
        report = file.media_revocation
        status_value = file.status.value if hasattr(file.status, "value") else file.status
        return cls(
            uuid=str(file.uuid),
            is_quarantined=bool(file.is_quarantined),
            legal_hold=bool(file.legal_hold),
            status=str(status_value),
            presign_revoked=report.complete if report.action == "revoke" else None,
            presign_tag_cleared=report.complete if report.action == "restore" else None,
            media_revocation=MediaRevocation.model_validate(report.to_wire()),
            takedown_origin=file.takedown_origin,
        )


class OrgMediaRevocation(BaseModel):
    """What an organization admin is told about the media URLs.

    No storage permissions, enforcer or per-object error: those describe the operator's
    infrastructure, which a tenant must not see. The operator gets them on the platform route,
    in the audit event and in the log.
    """

    action: Literal["revoke", "restore"]
    complete: bool
    # `revocation_incomplete` | `restore_incomplete` | None.
    reason: str | None = None
    exposure_seconds: int | None = None


class OrgQuarantineActionResponse(BaseModel):
    """Result of an organization admin's quarantine/release action."""

    uuid: str
    is_quarantined: bool
    legal_hold: bool
    status: str
    presign_revoked: bool | None = None
    presign_tag_cleared: bool | None = None
    media_revocation: OrgMediaRevocation | None = None
    takedown_origin: str | None = None

    @classmethod
    def from_action(cls, file: "MediaFile") -> "OrgQuarantineActionResponse":
        """The platform shape with the infrastructure detail removed."""
        full = QuarantineActionResponse.from_action(file)
        return cls(
            **full.model_dump(exclude={"media_revocation"}),
            media_revocation=OrgMediaRevocation.model_validate(
                file.media_revocation.to_tenant_wire()
            ),
        )


class LinkExternalIdentityRequest(BaseModel):
    """Deliberately link an existing account to an external identity (P1.3).

    The operator remedy referenced by ``auth/account_linking.py``: when a source
    cannot assert ``email_verified`` (Authentik hardcodes it false for every
    account) or an address simply collides, the automatic email-match link is
    refused and the login fails rather than guessing. This is the explicit
    alternative — an administrator sets the provider's own identifier on the
    account, so the *next* login matches by that identifier first and never
    reaches the email-match branch at all.

    Applying this to a ``local``-password account also converts its ``auth_type``
    to ``provider`` and revokes its sessions (issue #912) — see the endpoint's
    docstring for why, and for the one case (an already-external ``auth_type``)
    where that conversion deliberately does not happen.
    """

    provider: str = Field(..., description="'oidc', 'ldap', or 'pki'")
    identifier: str = Field(..., min_length=1, description="The provider's subject/uid/DN to link")

    @field_validator("provider")
    @classmethod
    def _provider_is_linkable(cls, value: str) -> str:
        from app.core.auth_types import AUTH_TYPE_LDAP
        from app.core.auth_types import AUTH_TYPE_OIDC
        from app.core.auth_types import AUTH_TYPE_PKI

        linkable = {AUTH_TYPE_OIDC, AUTH_TYPE_LDAP, AUTH_TYPE_PKI}
        if value not in linkable:
            raise ValueError(f"provider must be one of {sorted(linkable)}")
        return value

    @field_validator("identifier")
    @classmethod
    def _identifier_is_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("identifier must not be blank")
        return stripped


class LinkExternalIdentityResponse(BaseModel):
    """Result of linking an external identity to an account.

    ``auth_type`` is the account's ``auth_type`` AFTER this call — added because
    linking now has a second, non-obvious effect on a `local` account (issue
    #912: it converts `auth_type` to `provider` and revokes sessions). An API
    client needs to see that from the response, not a re-fetch.
    """

    success: bool
    provider: str
    identifier: str
    auth_type: str


class UpdateExternalEmailRequest(BaseModel):
    """Accept an IdP's new address for an already-linked account (issue #867).

    The sibling of ``LinkExternalIdentityRequest``, for the *other* half of the same
    problem. That one fixes "the identifier is missing, so the login falls through to
    the email-match branch and is refused". This one fixes "the identifier matches
    fine, but the source now asserts a different address than the one on file, so
    ``assert_provider_id_link_permitted`` refuses the corroboration check" — which,
    because that gate runs before every provider's profile refresh, is a **permanent**
    lockout with no self-service recovery.

    There is deliberately no ``provider`` field. The account is already linked; which
    column carries the identifier does not change what this writes, and asking for it
    would only create a way to get it wrong.

    The endpoint additionally refuses an ``auth_type == local`` account outright
    (issue #912) — even one that happens to carry an external identifier column, which
    is a legitimate SCIM-provisioned state (``scim_service.create_user``) and
    not something this request should be able to touch.
    """

    email: EmailStr = Field(..., description="The address the IdP now asserts for this account")


class UpdateExternalEmailResponse(BaseModel):
    """Result of accepting an IdP's new address for an account."""

    success: bool
    email: str
    previous_email: str
