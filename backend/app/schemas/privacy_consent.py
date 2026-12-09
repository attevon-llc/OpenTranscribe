"""Wire contract of the consent notices and consent records (issue #1132, lane L3).

* ``GET /privacy/consent/profiles/{uuid}``, ``POST .../grant`` and ``GET /privacy/consent/me`` are a
  person's own consent (a profile's state and history, recording a grant, the summary); the two
  administrator lists page every profile (``/admin/privacy/consent``; the active workspace's only
  in a multi-tenant deployment) or the organization's (``/org-admin/privacy/consent``). A profile
  that is not the caller's to manage is a 404.
* ``GET /privacy/notices`` returns every notice in force (:class:`NoticeOut`); ``PUT`` and
  ``DELETE /admin/privacy-notices/{key}`` (super_admin) set and clear an operator's text.
* A consent names the notice the person saw as a :class:`NoticeRefIn` (key, version, sha256 of the
  text served); a stale one is refused with 409 ``consent_notice_outdated``.

Error bodies (``detail``): 404 ``{"code": "unknown_notice"}``; 409 ``{"code": "version_exists"}`` (a
version number already served with other text), ``{"code": "consent_notice_outdated"}``,
``{"code": "consent_notice_required"}`` and ``{"code": "profile_restricted"}``; 422
``{"code": "invalid_notice"}``, ``{"code": "invalid_consent_method"}`` and
``{"code": "invalid_cursor"}``. Every shipped text is a template: not legal advice, counsel to
review.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from app.schemas.privacy_settings import LawfulBasis
from app.schemas.privacy_settings import NoticeKey

NoticeSource = Literal["built_in", "operator"]
SHA256_PATTERN = r"^[0-9a-f]{64}$"


class NoticeOut(BaseModel):
    """One consent notice as served."""

    key: str
    version: str
    sha256: str = Field(description="Hex SHA-256 of the UTF-8 bytes of ``markdown``.")
    title: str
    purpose: str
    markdown: str
    source: NoticeSource = Field(description="``built_in`` template, or the operator's own text.")
    locale: str = Field(description="Notices are English only; an operator supplies a translation.")


class NoticeOverrideIn(BaseModel):
    """``PUT /admin/privacy-notices/{key}``: the operator's own text."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=32)
    markdown: str = Field(min_length=1, max_length=20_000)


class NoticeRefIn(BaseModel):
    """The notice a person saw when they consented."""

    model_config = ConfigDict(extra="forbid")

    key: NoticeKey
    version: str = Field(min_length=1, max_length=32)
    sha256: str = Field(pattern=SHA256_PATTERN)


# --- consent records -------------------------------------------------------------------------

ConsentPurpose = Literal["voiceprint_create", "cross_recording_identification", "profile_sharing"]
ProfileConsentMethod = Literal["subject_self", "written_release_on_file", "admin_recorded"]
ConsentRecordAction = Literal["grant", "decline", "withdraw"]
ProfileConsentState = Literal["unspecified", "granted", "withdrawn"]


class ConsentRecordOut(BaseModel):
    """One record of a consent change: evidence of who agreed to what, on which text."""

    model_config = ConfigDict(from_attributes=True)

    uuid: UUID
    subject_kind: Literal["file", "profile"]
    action: ConsentRecordAction
    purpose: ConsentPurpose
    lawful_basis: LawfulBasis
    method: str
    notice_key: str | None = None
    notice_version: str | None = None
    notice_sha256: str | None = None
    locale: str | None = None
    evidence_reference: str | None = Field(
        default=None, description="The operator's own text, e.g. 'signed release R-123'."
    )
    recorded_at: datetime
    recorded_by_me: bool = Field(default=False, description="True when the caller recorded it.")


class ProfileConsentGrantIn(BaseModel):
    """``POST /privacy/consent/profiles/{profile_uuid}/grant``."""

    model_config = ConfigDict(extra="forbid")

    purpose: ConsentPurpose = "cross_recording_identification"
    method: ProfileConsentMethod
    notice: NoticeRefIn
    lawful_basis: LawfulBasis | None = Field(
        default=None, description="Omit for the instance's default lawful basis."
    )
    evidence_reference: str | None = Field(default=None, max_length=200)


class ProfileConsentOut(BaseModel):
    """``GET /privacy/consent/profiles/{profile_uuid}``: a profile's consent and its history."""

    profile_uuid: UUID
    state: ProfileConsentState
    restricted: bool
    restricted_at: datetime | None = None
    consent_required: bool = Field(
        description="While true, a profile that is not 'granted' is not matched against."
    )
    sharing_consent_required: bool
    notice_key: str = Field(description="The notice to show when asking for this consent.")
    notice_outdated: bool = Field(
        description="The current record was given against text that has since changed."
    )
    current_record: ConsentRecordOut | None = None
    records: list[ConsentRecordOut]
    next_cursor: str | None = None


class ConsentStateCounts(BaseModel):
    """How many rows of one kind sit in each consent state."""

    unspecified: int = 0
    granted: int = 0
    declined: int = Field(default=0, description="Recordings only.")
    withdrawn: int = Field(default=0, description="Profiles only.")


class ProfileConsentRow(BaseModel):
    """One profile in an administrator's consent list."""

    profile_uuid: UUID
    name: str
    owner_uuid: UUID
    state: ProfileConsentState
    restricted: bool
    purpose: ConsentPurpose | None = None
    notice_key: str | None = None
    notice_version: str | None = None
    recorded_at: datetime | None = None
    notice_outdated: bool


class ProfileConsentPage(BaseModel):
    """A cursor-paged list of profiles with their consent, newest first."""

    items: list[ProfileConsentRow]
    next_cursor: str | None = None


class MyConsentSummaryOut(BaseModel):
    """``GET /privacy/consent/me``: counts, and a page of the caller's own profiles."""

    profiles: ConsentStateCounts
    files: ConsentStateCounts
    consent_required: bool = Field(description="privacy.profile_consent_required is on.")
    upload_consent_required: bool = Field(description="Upload consent is required.")
    upload_notice_key: str = Field(
        description="The notice to show (and send back) with a per-recording consent."
    )
    profile_rows: ProfileConsentPage
