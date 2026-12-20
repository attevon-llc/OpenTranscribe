"""The documents inside a privacy export archive (issues #1132, #796).

An archive is a ZIP of JSON members; this module is the one description of each of them. The
writer builds them from these models, the tests read them back through the same models, and a
person (or another program) can validate them against the published shape
(``Model.model_json_schema()``; Pydantic docs, "JSON Schema").

Members, relative to the archive root:

* ``manifest.json``: :class:`Manifest`, written last so its counts and exclusions are complete.
* ``account.json``: :class:`AccountOut` (account and organization scopes).
* ``files/<file uuid>/metadata.json``: :class:`FileEntry`.
* ``files/<file uuid>/transcript.json``: the ``opentranscribe.transcript`` version 2 document
  (:class:`~app.schemas.transcript_export_v2.TranscriptExportV2`), exactly what the importer
  reads, so every transcript in the archive can be re-imported.
* ``speaker_profiles/<profile uuid>.json``: :class:`ProfileEntry`. Raw voiceprint vectors are NOT
  exported (a derived template, not data the person provided; issue #1132 decision D7): the
  entry describes the template instead (count, dates, consent).
* ``chat/<conversation uuid>.json``: :class:`ChatConversationEntry`.
* ``consent_records.jsonl`` / ``requests.jsonl``: one :class:`ConsentRecordEntry` /
  :class:`DsrEntry` per line, so a long history streams.

Unknown fields are ignored on read, so a later minor version of the archive still parses.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final
from typing import Literal
from typing import cast
from typing import get_args

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

EXPORT_SCHEMA: Final = "opentranscribe.account_export"
EXPORT_SCHEMA_VERSION: Final = 1

#: Who an archive is for: the account, one speaker profile, or a member inside an organization.
ExportScope = Literal["account", "profile", "org_member"]


def as_scope(value: str) -> ExportScope:
    """``value`` as an :data:`ExportScope`; ``ValueError`` for anything else."""
    if value not in get_args(ExportScope):
        raise ValueError(f"unknown export scope: {value}")
    return cast(ExportScope, value)


#: Archive member names; one place so the writer, the reader tests and the docs agree.
MANIFEST_MEMBER = "manifest.json"
ACCOUNT_MEMBER = "account.json"
CONSENT_RECORDS_MEMBER = "consent_records.jsonl"
REQUESTS_MEMBER = "requests.jsonl"


def file_metadata_member(file_uuid: str) -> str:
    """Member path of a file's metadata document."""
    return f"files/{file_uuid}/metadata.json"


def file_transcript_member(file_uuid: str) -> str:
    """Member path of a file's transcript document (the importable v2 export)."""
    return f"files/{file_uuid}/transcript.json"


def profile_member(profile_uuid: str) -> str:
    """Member path of a speaker profile document."""
    return f"speaker_profiles/{profile_uuid}.json"


def conversation_member(conversation_uuid: str) -> str:
    """Member path of a chat conversation document."""
    return f"chat/{conversation_uuid}.json"


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class Exclusion(_Model):
    """Something the archive does not contain, and why (nothing is dropped silently)."""

    kind: Literal["file", "transcript"]
    uuid: str
    reason: Literal["unavailable", "redaction_pending", "redaction_unavailable"]


class Manifest(_Model):
    """What the archive is, for whom, what it holds and what it leaves out."""

    schema_id: Literal["opentranscribe.account_export"] = Field(alias="schema")
    schema_version: Literal[1]
    generated_at: datetime
    scope: ExportScope
    subject_uuid: str = Field(description="The person whose data this is.")
    profile_uuid: str | None = Field(None, description="Set for a profile export.")
    organization_uuid: str | None = Field(
        None, description="Set for an organization-member export."
    )
    counts: dict[str, int] = Field(default_factory=dict)
    exclusions: list[Exclusion] = Field(default_factory=list)
    redaction_applied: bool = Field(
        description=(
            "True when the transcripts were masked under the person's redaction policy "
            "(an administrator's export lock always applies)."
        )
    )
    notes: list[str] = Field(
        default_factory=list,
        description="Plain statements about scope, for example that voiceprint vectors are omitted.",
    )


class AccountOut(_Model):
    """The non-secret fields of the account. Never a password hash, token, MFA secret or API key."""

    uuid: str
    email: str
    full_name: str | None = None
    role: str
    auth_type: str | None = None
    is_active: bool
    email_verified: bool
    created_at: datetime | None = None
    last_login_at: datetime | None = None


class TagOut(_Model):
    """A tag on a file."""

    name: str
    source: str | None = None


class CollectionOut(_Model):
    """One of the person's own collections a file is in."""

    uuid: str
    name: str


class ConsentRecordEntry(_Model):
    """One consent record (who recorded what, when, under which notice). Evidence, not a vector."""

    uuid: str
    subject_kind: str
    subject_uuid: str
    action: str
    purpose: str
    lawful_basis: str
    method: str
    notice_key: str | None = None
    notice_version: str | None = None
    notice_sha256: str | None = None
    locale: str | None = None
    evidence_reference: str | None = None
    recorded_at: datetime


class FileEntry(_Model):
    """A recording's own facts: the media metadata, its labels and its consent. No media bytes."""

    uuid: str
    filename: str | None = None
    title: str | None = None
    content_type: str | None = None
    file_size: int | None = None
    duration: float | None = None
    language: str | None = None
    status: str
    source_kind: str | None = None
    upload_time: datetime | None = None
    completed_at: datetime | None = None
    recorded_date: datetime | None = None
    recorded_date_source: str | None = None
    tags: list[TagOut] = Field(default_factory=list)
    collections: list[CollectionOut] = Field(default_factory=list)
    voiceprint_consent: str
    voiceprint_consent_at: datetime | None = None
    transcript_member: str | None = Field(
        None, description="Path of the transcript document, or null when there is none."
    )


class ProfileOccurrence(_Model):
    """A recording where a person's voice was matched to this profile."""

    file_uuid: str
    speaker_uuid: str
    speaker_label: str
    display_name: str | None = None
    verified: bool = False


class ProfileEntry(_Model):
    """A speaker profile as metadata (decision D7): the vector itself is not part of the export."""

    uuid: str
    name: str
    description: str | None = None
    created_at: datetime | None = None
    last_interaction_at: datetime | None = None
    consent_state: str
    restricted: bool
    voiceprint: dict[str, int | str | None] = Field(
        default_factory=dict,
        description="What the voiceprint is, never its values: embedding count and update date.",
    )
    occurrences: list[ProfileOccurrence] = Field(default_factory=list)


class ChatMessageEntry(_Model):
    """One chat message.

    ``source_state`` is ``source_deleted`` (the text is kept, its recording is gone) or
    ``withdrawn`` (the text is empty because an erasure or a takedown reached the recording it
    drew on), and absent otherwise.
    """

    uuid: str
    role: str
    content: str
    created_at: datetime | None = None
    source_state: str | None = None


class ChatConversationEntry(_Model):
    """A chat thread with its messages (message text is masked when it is stored)."""

    uuid: str
    title: str | None = None
    created_at: datetime | None = None
    last_message_at: datetime | None = None
    messages: list[ChatMessageEntry] = Field(default_factory=list)


class DsrEntry(_Model):
    """One of the person's data subject requests and how it was answered."""

    uuid: str
    kind: str
    status: str
    channel: str
    received_at: datetime
    due_at: datetime
    extended_due_at: datetime | None = None
    completed_at: datetime | None = None
    outcome: str | None = None
    message: str | None = None
    response_note: str | None = None
