"""Turn a person's rows into archive documents (issues #1132, #796).

Pure assembly over the repository reads in ``services/privacy/export_collect_queries``: every
function takes one page of parents and returns plain Pydantic documents, so the builder can page
through any account with bounded memory. Nothing here commits or opens its own session.

Transcripts are the one place content leaves the system, so they go through the same gates every
other export surface applies, resolved at RUN time from the person's id (never carried through the
Celery signature; ``services/redaction/export_policy.py`` argues why):

* the person's effective redaction policy with the administrator floor and any organization floor
  folded in; an unreadable policy withholds the transcript (``redaction_unavailable``), never
  exports it raw;
* a file whose detection scan has not finished is withheld (``redaction_pending``);
* ``export_locked`` always wins (``resolve_export_reveal``), and the export never reveals a
  masked category: ``reveal_requested`` is False;
* trashed and quarantined files are not exported and are listed as ``unavailable`` (a quarantined
  file is deliberately indistinguishable from a deleted one);
* a held file is exported: a hold freezes changes, not reading.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.core.redaction_config import EffectiveRedactionConfig
from app.models.chat import ChatMessage
from app.models.comment import Comment
from app.models.data_subject_request import DataSubjectRequest
from app.models.media import MediaFile
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.models.voiceprint_consent_record import VoiceprintConsentRecord
from app.services.chat.derived_message_policy import read_view
from app.services.chat.message_source_queries import quarantined_source_message_ids
from app.services.files.file_route_queries import list_comments_by_time
from app.services.files.file_route_queries import list_file_speakers
from app.services.files.file_route_queries import list_ordered_segments
from app.services.privacy import export_collect_queries as q
from app.services.privacy.export import archive_schema as schema
from app.services.redaction.export_policy import export_masking_is_pending
from app.services.redaction.export_policy import resolve_export_reveal
from app.services.redaction.summary_redaction import SummaryMaskingUnavailableError
from app.services.transcripts.transcript_export_markdown import MarkdownMeta
from app.services.transcripts.transcript_export_service import build_export_content
from app.services.transcripts.transcript_export_summary import summary_for_export
from app.utils.download_names import download_base_name

if TYPE_CHECKING:
    from app.services.privacy.export.archive_schema import Exclusion

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExportTarget:
    """Whose data an export holds and how far it reaches."""

    user_id: int
    user_uuid: str
    scope: schema.ExportScope
    organization_id: int | None = None
    profile_id: int | None = None
    profile_uuid: str | None = None


class RedactionUnavailableError(Exception):
    """The person's redaction policy could not be read (the transcript is withheld)."""


@dataclass
class RedactionResolver:
    """The person's effective policy per organization, read once and reused for every file."""

    user_id: int
    _cache: dict[int | None, EffectiveRedactionConfig] = field(default_factory=dict)

    def for_organization(
        self, db: Session, organization_id: int | None
    ) -> EffectiveRedactionConfig:
        """The policy for files stamped with ``organization_id`` (``None`` = personal)."""
        if organization_id not in self._cache:
            from app.services.redaction.config import resolve_effective_config

            try:
                self._cache[organization_id] = resolve_effective_config(
                    db, self.user_id, organization_id=organization_id
                )
            except Exception as exc:  # fail closed: any failure withholds, never exports raw
                logger.error(
                    "Export could not resolve the redaction policy: %s", type(exc).__name__
                )
                raise RedactionUnavailableError from exc
        return self._cache[organization_id]


@dataclass
class BuiltFile:
    """One file's documents plus what was withheld from it."""

    uuid: str
    entry: schema.FileEntry
    transcript_json: str | None
    exclusions: list[Exclusion]
    masked: bool


def account_entry(user: User) -> schema.AccountOut:
    """The non-secret account fields (an explicit allowlist: nothing is copied by default)."""
    return schema.AccountOut(
        uuid=str(user.uuid),
        email=str(user.email),
        full_name=user.full_name,
        role=str(user.role),
        auth_type=str(user.auth_type) if user.auth_type is not None else None,
        is_active=bool(user.is_active),
        email_verified=bool(user.email_verified),
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


def consent_entry(record: VoiceprintConsentRecord) -> schema.ConsentRecordEntry:
    """A consent record as evidence (who the person is stays out: only the subject's uuid)."""
    return schema.ConsentRecordEntry(
        uuid=str(record.uuid),
        subject_kind=record.subject_kind,
        subject_uuid=str(record.subject_uuid),
        action=record.action,
        purpose=record.purpose,
        lawful_basis=record.lawful_basis,
        method=record.method,
        notice_key=record.notice_key,
        notice_version=record.notice_version,
        notice_sha256=record.notice_sha256,
        locale=record.locale,
        evidence_reference=record.evidence_reference,
        recorded_at=record.recorded_at,
    )


def dsr_entry(row: DataSubjectRequest) -> schema.DsrEntry:
    """One of the person's requests."""
    return schema.DsrEntry(
        uuid=str(row.uuid),
        kind=row.kind,
        status=row.status,
        channel=row.channel,
        received_at=row.received_at,
        due_at=row.due_at,
        extended_due_at=row.extended_due_at,
        completed_at=row.completed_at,
        outcome=row.outcome,
        message=row.message,
        response_note=row.response_note,
    )


def profile_entries(
    db: Session, target: ExportTarget, profiles: list[SpeakerProfile]
) -> list[schema.ProfileEntry]:
    """A page of profiles as metadata: no vector, one occurrences query for the whole page."""
    occurrences = q.occurrences_by_profile(db, [int(p.id) for p in profiles], target.user_id)
    return [
        schema.ProfileEntry(
            uuid=str(p.uuid),
            name=str(p.name),
            description=p.description,
            created_at=p.created_at,
            last_interaction_at=p.last_interaction_at,
            consent_state=str(p.consent_state),
            restricted=p.restricted_at is not None,
            voiceprint={
                "embedding_count": int(p.embedding_count or 0),
                "last_embedding_update": (
                    p.last_embedding_update.isoformat() if p.last_embedding_update else None
                ),
            },
            occurrences=[
                schema.ProfileOccurrence(
                    file_uuid=file_uuid,
                    speaker_uuid=str(sp.uuid),
                    speaker_label=str(sp.name),
                    display_name=sp.display_name,
                    verified=bool(sp.verified),
                )
                for sp, file_uuid in occurrences.get(int(p.id), [])
            ],
        )
        for p in profiles
    ]


def _message_entry(message: ChatMessage, *, hidden: bool) -> schema.ChatMessageEntry:
    content, _reasoning, state, _metadata = read_view(
        message.content, None, message.source_state, None, hidden_by_takedown=hidden
    )
    return schema.ChatMessageEntry(
        uuid=str(message.uuid),
        role=message.role,
        content=content,
        created_at=message.created_at,
        source_state=state,
    )


def conversation_entries(db: Session, conversations: list) -> list[schema.ChatConversationEntry]:
    """A page of chat conversations with their messages.

    One messages query and one takedown query for the page. An answer that was withdrawn, or
    that drew on a recording now under takedown, exports empty with ``source_state`` saying
    why (issue #1213): the person's own export must not carry text the app no longer shows.
    """
    messages = q.messages_by_conversation(db, [int(c.id) for c in conversations])
    hidden = quarantined_source_message_ids(
        db, [int(m.id) for page in messages.values() for m in page]
    )
    return [
        schema.ChatConversationEntry(
            uuid=str(c.uuid),
            title=c.title,
            created_at=c.created_at,
            last_message_at=c.last_message_at,
            messages=[
                _message_entry(m, hidden=int(m.id) in hidden) for m in messages.get(int(c.id), [])
            ],
        )
        for c in conversations
    ]


def _meta(media_file: MediaFile, masked: bool) -> MarkdownMeta:
    source_name = media_file.filename or str(media_file.uuid)
    recorded = media_file.recorded_date
    return MarkdownMeta(
        title=media_file.title
        or download_base_name(source_name, live=bool(media_file.live))
        or source_name,
        recorded_date=recorded.date().isoformat() if recorded else None,
        date_source=media_file.recorded_date_source,
        duration_seconds=media_file.duration,
        language=media_file.language,
        file_uuid=str(media_file.uuid),
        redacted=masked,
    )


def _transcript(
    db: Session, media_file: MediaFile, target: ExportTarget, resolver: RedactionResolver
) -> tuple[str | None, Exclusion | None, bool]:
    """``(transcript json, why it was withheld, whether masking applied)`` for one file."""
    file_uuid = str(media_file.uuid)
    if media_file.status != FileStatus.COMPLETED:
        return None, None, False
    try:
        cfg = resolver.for_organization(db, media_file.organization_id)
    except RedactionUnavailableError:
        return (
            None,
            schema.Exclusion(kind="transcript", uuid=file_uuid, reason="redaction_unavailable"),
            False,
        )
    if export_masking_is_pending(cfg, media_file.redaction_status):
        return (
            None,
            schema.Exclusion(kind="transcript", uuid=file_uuid, reason="redaction_pending"),
            False,
        )
    reveal = resolve_export_reveal(
        cfg, reveal_requested=False, is_owner=True, admin_reveal_allowed=False
    )
    masked = bool(cfg.masks_anything and (cfg.enabled_categories - reveal))
    segments = list_ordered_segments(db, int(media_file.id))
    if not segments:
        return None, None, False
    try:
        summary = summary_for_export(media_file.summary_data, cfg, reveal)
    except SummaryMaskingUnavailableError:
        return (
            None,
            schema.Exclusion(kind="transcript", uuid=file_uuid, reason="redaction_unavailable"),
            False,
        )
    # Only the person's own comments: another member's words are not this person's data.
    comments: list[Comment] = [
        c for c in list_comments_by_time(db, int(media_file.id)) if c.user_id == target.user_id
    ]
    content = build_export_content(
        export_format="json",
        segments=segments,
        speakers=list_file_speakers(db, int(media_file.id)),
        comments=comments,
        include_comments=True,
        filename=media_file.filename,
        duration=media_file.duration,
        redaction_cfg=cfg,
        reveal_categories=reveal,
        markdown_meta=_meta(media_file, masked),
        summary=summary,
    )
    return content, None, masked


def iter_built_files(
    db: Session, target: ExportTarget, files: list[MediaFile], resolver: RedactionResolver
) -> Iterator[BuiltFile]:
    """One page of files as documents, one at a time so the caller can write each at once."""
    ids = [int(f.id) for f in files]
    tags = q.tags_by_file(db, ids)
    collections = q.collections_by_file(db, ids, target.user_id)
    for media_file in files:
        transcript, exclusion, masked = _transcript(db, media_file, target, resolver)
        file_uuid = str(media_file.uuid)
        yield BuiltFile(
            uuid=file_uuid,
            entry=schema.FileEntry(
                uuid=file_uuid,
                filename=media_file.filename,
                title=media_file.title,
                content_type=media_file.content_type,
                file_size=media_file.file_size,
                duration=media_file.duration,
                language=media_file.language,
                status=str(getattr(media_file.status, "value", media_file.status)),
                source_kind=media_file.source_kind,
                upload_time=media_file.upload_time,
                completed_at=media_file.completed_at,
                recorded_date=media_file.recorded_date,
                recorded_date_source=media_file.recorded_date_source,
                tags=[schema.TagOut(name=n, source=s) for n, s in tags.get(int(media_file.id), [])],
                collections=[
                    schema.CollectionOut(uuid=u, name=n)
                    for u, n in collections.get(int(media_file.id), [])
                ],
                voiceprint_consent=str(media_file.voiceprint_consent),
                voiceprint_consent_at=media_file.voiceprint_consent_at,
                transcript_member=(
                    schema.file_transcript_member(file_uuid) if transcript is not None else None
                ),
            ),
            transcript_json=transcript,
            exclusions=[exclusion] if exclusion else [],
            masked=masked,
        )
