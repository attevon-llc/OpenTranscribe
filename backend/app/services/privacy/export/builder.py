"""Build one export archive on disk, page by page (issues #1132, #796).

Memory is bounded by one page: every loop reads a page of ids in its own short database session,
turns it into documents, writes them into the archive and drops them. No session is held while
the finished archive is uploaded (that is the task's job, afterwards). The manifest is written
last because its counts and exclusions are only known at the end.

What each scope contains:

* ``account``: account, every file (metadata and, when it may leave, its transcript), speaker
  profiles (metadata only), chat conversations, consent records, the person's own requests.
* ``org_member``: the same limited to rows stamped with the organization; no requests (those are
  the person's own, not the organization's data).
* ``profile``: one speaker profile with its occurrences and consent records.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.privacy_defaults import PRIVACY_EXPORT_FILE_PAGE_SIZE
from app.core.privacy_defaults import PRIVACY_EXPORT_MAX_BYTES
from app.core.privacy_defaults import PRIVACY_EXPORT_PAGE_SIZE
from app.db.session_utils import session_scope
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.services.privacy import dsr_queries
from app.services.privacy import export_collect_queries as q
from app.services.privacy.export import archive_schema as schema
from app.services.privacy.export import collect
from app.services.privacy.export.writer import ArchiveResult
from app.services.privacy.export.writer import ArchiveWriter

#: Chat conversations per page: each carries all its messages.
_CONVERSATION_PAGE = 50

NOTES = (
    "Speaker voiceprint vectors are not included: they are derived templates, described here by "
    "count and date only.",
    "Transcripts are masked under the redaction policy that applied to the person when the "
    "archive was built; an administrator's export lock always applies.",
)


@dataclass
class BuildResult:
    """What the archive holds and what it leaves out."""

    archive: ArchiveResult
    counts: dict[str, int] = field(default_factory=dict)
    exclusions: list[schema.Exclusion] = field(default_factory=list)
    redaction_applied: bool = False


def _paged(
    fetch: Callable[[Session, int | None], tuple[list[Any], int | None]],
) -> Iterator[Any]:
    """Pages of already-converted documents; each page is read in its own short session."""
    after: int | None = None
    while True:
        with session_scope() as db:
            docs, after = fetch(db, after)
        yield from docs
        if after is None:
            return


def _write_files(writer: ArchiveWriter, target: collect.ExportTarget, result: BuildResult) -> None:
    resolver = collect.RedactionResolver(target.user_id)
    after: int | None = None
    while True:
        with session_scope() as db:
            files = q.file_page(
                db, target.user_id, target.organization_id, after, PRIVACY_EXPORT_FILE_PAGE_SIZE
            )
            for built in collect.iter_built_files(db, target, files, resolver):
                writer.add_model(schema.file_metadata_member(built.uuid), built.entry)
                if built.transcript_json is not None:
                    writer.add_text(
                        schema.file_transcript_member(built.uuid), built.transcript_json
                    )
                    result.counts["transcripts"] += 1
                result.counts["files"] += 1
                result.exclusions.extend(built.exclusions)
                result.redaction_applied = result.redaction_applied or built.masked
            last = int(files[-1].id) if files else None
        if len(files) < PRIVACY_EXPORT_FILE_PAGE_SIZE or last is None:
            break
        after = last
    after = None
    while True:
        with session_scope() as db:
            gone = q.unavailable_file_page(
                db, target.user_id, target.organization_id, after, PRIVACY_EXPORT_PAGE_SIZE
            )
        result.exclusions.extend(
            schema.Exclusion(kind="file", uuid=uuid, reason="unavailable") for _, uuid in gone
        )
        if len(gone) < PRIVACY_EXPORT_PAGE_SIZE:
            break
        after = gone[-1][0]


def _write_profiles(
    writer: ArchiveWriter, target: collect.ExportTarget, result: BuildResult
) -> None:
    def fetch(db: Session, after: int | None) -> tuple[list[Any], int | None]:
        rows = q.profile_page(
            db, target.user_id, target.organization_id, after, PRIVACY_EXPORT_PAGE_SIZE
        )
        docs = collect.profile_entries(db, target, rows)
        more = len(rows) == PRIVACY_EXPORT_PAGE_SIZE
        return docs, int(rows[-1].id) if more else None

    for doc in _paged(fetch):
        writer.add_model(schema.profile_member(doc.uuid), doc)
        result.counts["speaker_profiles"] += 1


def _write_conversations(
    writer: ArchiveWriter, target: collect.ExportTarget, result: BuildResult
) -> None:
    def fetch(db: Session, after: int | None) -> tuple[list[Any], int | None]:
        rows = q.conversation_page(
            db, target.user_id, target.organization_id, after, _CONVERSATION_PAGE
        )
        docs = collect.conversation_entries(db, rows)
        return docs, int(rows[-1].id) if len(rows) == _CONVERSATION_PAGE else None

    for doc in _paged(fetch):
        writer.add_model(schema.conversation_member(doc.uuid), doc)
        result.counts["chat_conversations"] += 1


def _write_consent_records(
    writer: ArchiveWriter,
    fetch: Callable[[Session, int | None], tuple[list[Any], int | None]],
    result: BuildResult,
) -> None:
    result.counts["consent_records"] = writer.add_lines(
        schema.CONSENT_RECORDS_MEMBER, _paged(fetch)
    )


def _write_requests(
    writer: ArchiveWriter, target: collect.ExportTarget, result: BuildResult
) -> None:
    def fetch(db: Session, cursor: int | None) -> tuple[list[Any], int | None]:
        # The repository pages newest first; the cursor is the last id seen.
        rows = dsr_queries.requests_for_subject_page(
            db, target.user_id, cursor, PRIVACY_EXPORT_PAGE_SIZE
        )
        docs = [collect.dsr_entry(r) for r in rows]
        return docs, int(rows[-1].id) if len(rows) == PRIVACY_EXPORT_PAGE_SIZE else None

    result.counts["requests"] = writer.add_lines(schema.REQUESTS_MEMBER, _paged(fetch))


def _build_profile_scope(
    writer: ArchiveWriter, target: collect.ExportTarget, result: BuildResult
) -> None:
    assert target.profile_id is not None
    with session_scope() as db:
        profile = db.get(SpeakerProfile, target.profile_id)
        if profile is None or int(profile.user_id) != target.user_id:
            raise LookupError("profile_not_found")
        entry = collect.profile_entries(db, target, [profile])[0]
    writer.add_model(schema.profile_member(entry.uuid), entry)
    result.counts["speaker_profiles"] = 1

    def fetch(db: Session, after: int | None) -> tuple[list[Any], int | None]:
        rows = q.profile_consent_record_page(
            db, int(target.profile_id or 0), after, PRIVACY_EXPORT_PAGE_SIZE
        )
        docs = [collect.consent_entry(r) for r in rows]
        return docs, int(rows[-1].id) if len(rows) == PRIVACY_EXPORT_PAGE_SIZE else None

    _write_consent_records(writer, fetch, result)


def _build_person_scope(
    writer: ArchiveWriter, target: collect.ExportTarget, result: BuildResult
) -> None:
    with session_scope() as db:
        user = db.get(User, target.user_id)
        if user is None:
            raise LookupError("user_not_found")
        writer.add_model(schema.ACCOUNT_MEMBER, collect.account_entry(user))
    _write_files(writer, target, result)
    _write_profiles(writer, target, result)
    _write_conversations(writer, target, result)

    def fetch(db: Session, after: int | None) -> tuple[list[Any], int | None]:
        rows = q.consent_record_page(
            db, target.user_id, target.organization_id, after, PRIVACY_EXPORT_PAGE_SIZE
        )
        docs = [collect.consent_entry(r) for r in rows]
        return docs, int(rows[-1].id) if len(rows) == PRIVACY_EXPORT_PAGE_SIZE else None

    _write_consent_records(writer, fetch, result)
    if target.scope == "account":
        _write_requests(writer, target, result)


def build_archive(
    target: collect.ExportTarget,
    path: Path,
    *,
    now: datetime,
    max_bytes: int = PRIVACY_EXPORT_MAX_BYTES,
) -> BuildResult:
    """Write the archive for ``target`` to ``path``.

    Raises:
        ExportTooLargeError: The archive passed ``max_bytes``; ``path`` holds a partial file the
            caller must delete.
        LookupError: The person or profile no longer exists.
    """
    organization_uuid: str | None = None
    if target.organization_id is not None:
        with session_scope() as db:
            organization_uuid = q.organization_uuid(db, target.organization_id)
    result = BuildResult(archive=ArchiveResult(0, ""))
    result.counts = {"files": 0, "transcripts": 0, "speaker_profiles": 0, "chat_conversations": 0}
    with ArchiveWriter(path, max_bytes=max_bytes) as writer:
        if target.scope == "profile":
            _build_profile_scope(writer, target, result)
        else:
            _build_person_scope(writer, target, result)
        writer.add_model(
            schema.MANIFEST_MEMBER,
            schema.Manifest(
                schema_id=schema.EXPORT_SCHEMA,
                schema_version=schema.EXPORT_SCHEMA_VERSION,
                generated_at=now,
                scope=target.scope,
                subject_uuid=target.user_uuid,
                profile_uuid=target.profile_uuid,
                organization_uuid=organization_uuid,
                counts=result.counts,
                exclusions=result.exclusions,
                redaction_applied=result.redaction_applied,
                notes=list(NOTES),
            ),
        )
    assert writer.result is not None
    result.archive = writer.result
    return result
