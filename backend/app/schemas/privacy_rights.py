"""Wire contract of exports and data subject requests (issues #1132, #796).

Routes (``api/endpoints/privacy_rights.py``), all UUIDs, never integer ids:

* the person: ``POST|GET /privacy/me/exports``, ``GET /privacy/me/exports/{uuid}``,
  ``POST /privacy/me/exports/{uuid}/download``, ``POST|GET /privacy/me/requests``,
  ``POST /privacy/me/requests/{uuid}/cancel``;
* a super administrator: ``POST /admin/privacy/exports``, ``GET|POST /admin/privacy/requests``,
  ``GET|PATCH /admin/privacy/requests/{uuid}``;
* an organization administrator: the same under ``/org-admin/privacy``, limited to the
  organization (``POST /org-admin/privacy/exports`` exports a member's rows stamped with it).

Lists are keyset-paged (``cursor`` is opaque, ``next_cursor`` is null on the last page). Error
bodies carry ``detail = {"code": ...}``:

* exports: 409 ``export_disabled`` (self-service export is off), 409 ``export_not_ready``,
  404 for an export, profile, person or request that is not the caller's to see;
* requests: 409 ``not_open`` (already closed or moved), 409 ``already_extended``, 409
  ``link_mismatch`` (the object is not this subject's), 422 ``invalid_outcome`` /
  ``note_required`` / ``reason_required`` / ``extension_too_long`` / ``extension_not_later`` /
  ``received_at_out_of_range`` / ``subject_required``, 403 ``reauth_required`` (erasure shortcut),
  and the self-erasure refusals (``request_exists``, ``last_super_admin``, 503
  ``ledger_unavailable``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import SecretStr
from pydantic import model_validator

ExportScopeIn = Literal["account", "profile"]
ExportStatus = Literal["pending", "running", "ready", "failed", "expired"]
DsrKind = Literal["access", "export", "erasure", "rectification", "restriction", "objection"]
DsrStatus = Literal["received", "in_progress", "completed", "rejected", "cancelled"]
DsrChannel = Literal["self_service", "admin_recorded"]
DsrOutcome = Literal[
    "fulfilled",
    "partially_fulfilled",
    "refused_identity",
    "refused_exemption",
    "withdrawn_by_subject",
    "no_data",
]
DsrMoveStatus = Literal["in_progress", "completed", "rejected"]


class ExportCreate(BaseModel):
    """Ask for an export of the caller's own data."""

    model_config = ConfigDict(extra="forbid")

    scope: ExportScopeIn
    profile_uuid: UUID | None = None

    @model_validator(mode="after")
    def _profile_matches_scope(self) -> ExportCreate:
        if (self.scope == "profile") != (self.profile_uuid is not None):
            raise ValueError("profile_uuid is required for scope 'profile' and only then")
        return self


class AdminExportCreate(ExportCreate):
    """A super administrator exports a person's data (for example to answer a request)."""

    user_uuid: UUID
    dsr_uuid: UUID | None = None


class OrgExportCreate(BaseModel):
    """An organization administrator exports a member's rows stamped with the organization."""

    model_config = ConfigDict(extra="forbid")

    user_uuid: UUID
    dsr_uuid: UUID | None = None


class ExportOut(BaseModel):
    """An export job and, once ready, what the archive holds. Never the object key."""

    model_config = ConfigDict(from_attributes=True)

    uuid: UUID
    scope: Literal["account", "profile", "org_member"]
    status: ExportStatus
    profile_uuid: UUID | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    size_bytes: int | None = None
    sha256: str | None = None
    error_code: str | None = None
    created_at: datetime
    finished_at: datetime | None = None
    expires_at: datetime | None = None


class ExportPage(BaseModel):
    """A page of the caller's exports, newest first."""

    items: list[ExportOut]
    next_cursor: str | None = None


class ExportDownload(BaseModel):
    """A short-lived presigned link; ``expires_at`` is when the ARCHIVE goes away."""

    url: str
    expires_at: datetime


class DsrCreate(BaseModel):
    """The caller's own request. ``password`` / ``mfa_code`` only matter for ``erasure``."""

    model_config = ConfigDict(extra="forbid")

    kind: DsrKind
    message: str | None = Field(None, max_length=2000)
    profile_uuid: UUID | None = None
    password: SecretStr | None = None
    mfa_code: str | None = Field(None, max_length=16)


class AdminDsrCreate(BaseModel):
    """A request recorded by an administrator (it arrived by mail, phone or in person)."""

    model_config = ConfigDict(extra="forbid")

    kind: DsrKind
    subject_user_uuid: UUID | None = None
    subject_reference: str | None = Field(None, max_length=200)
    message: str | None = Field(None, max_length=2000)
    received_at: datetime | None = None

    @model_validator(mode="after")
    def _names_a_subject(self) -> AdminDsrCreate:
        if self.subject_user_uuid is None and not (self.subject_reference or "").strip():
            raise ValueError("subject_user_uuid or subject_reference is required")
        return self


class DsrPatch(BaseModel):
    """Move, extend or link a request. Applied in that order, in one transaction."""

    model_config = ConfigDict(extra="forbid")

    status: DsrMoveStatus | None = None
    outcome: DsrOutcome | None = None
    response_note: str | None = Field(None, max_length=2000)
    extended_due_at: datetime | None = None
    extension_reason: str | None = Field(None, max_length=500)
    export_uuid: UUID | None = None
    erasure_ledger_uuid: UUID | None = None
    consent_record_uuid: UUID | None = None

    @model_validator(mode="after")
    def _coherent(self) -> DsrPatch:
        if not self.model_fields_set:
            raise ValueError("nothing to change")
        if (self.extended_due_at is None) != (self.extension_reason is None):
            raise ValueError("extended_due_at and extension_reason go together")
        if self.status in ("completed", "rejected") and self.outcome is None:
            raise ValueError("outcome is required when closing a request")
        if self.status not in ("completed", "rejected") and self.outcome is not None:
            raise ValueError("outcome only applies when closing a request")
        return self


class DsrOut(BaseModel):
    """A request as its subject and an administrator see it."""

    uuid: UUID
    kind: DsrKind
    status: DsrStatus
    channel: DsrChannel
    subject_user_uuid: UUID | None = None
    subject_reference: str | None = None
    profile_uuid: UUID | None = None
    requested_by_user_uuid: UUID | None = None
    handled_by_user_uuid: UUID | None = None
    message: str | None = None
    received_at: datetime
    due_at: datetime
    extended_due_at: datetime | None = None
    extension_reason: str | None = None
    effective_due_at: datetime
    overdue: bool
    completed_at: datetime | None = None
    outcome: DsrOutcome | None = None
    response_note: str | None = None
    export: ExportOut | None = None
    erasure_ledger_uuid: UUID | None = None
    consent_record_uuid: UUID | None = None


class DsrPage(BaseModel):
    """A page of requests; the administrator's list puts overdue ones first via ``overdue=true``."""

    items: list[DsrOut]
    next_cursor: str | None = None
