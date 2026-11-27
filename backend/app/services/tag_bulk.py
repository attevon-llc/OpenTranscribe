"""Applying one tag to many files: the bulk rail's tag verbs.

The rail resolves the tag once for the whole batch (:func:`resolve_bulk_tag`), applies it to
each file with its own permission check, savepoint and commit (:func:`apply_tag_to_file`), and
reindexes the changed files at the end (:func:`refresh_tagged_files`). One file's failure never
undoes another's change.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.constants import TAG_SOURCE_MANUAL
from app.core.exceptions import AccessDeniedError
from app.db.savepoint import isolated
from app.models.media import MediaFile
from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.permission_service import PermissionService
from app.services.platform_bypass import PlatformBypass
from app.services.tag_files import add_file_tag
from app.services.tag_files import remove_file_tag
from app.services.tag_scope import is_system_tag
from app.services.tag_service import TAG_NAME_REQUIRED
from app.services.tag_service import InvalidTagNameError
from app.services.tag_service import clean_tag_name
from app.services.tag_service import insert_tag_or_reread
from app.services.tag_service import lookup_existing_tag
from app.services.tag_service import normalize_tag_name
from app.services.tag_service import on_tags_changed

logger = logging.getLogger(__name__)

ADD_TAG_ACTION = "add_tag"
REMOVE_TAG_ACTION = "remove_tag"
TAG_ACTIONS = frozenset({ADD_TAG_ACTION, REMOVE_TAG_ACTION})

#: What the caller needs on a file to change its tags (also used by attach and detach).
REQUIRED_PERMISSION = "editor"

PERMISSION_ERROR = "PERMISSION_DENIED"
MUTATION_ERROR = "TAG_UPDATE_FAILED"
TENANT_MISMATCH_ERROR = "TAG_TENANT_MISMATCH"
TENANT_MISMATCH_MESSAGE = "This tag belongs to a different organization than the file"


class BulkTagOutcome(StrEnum):
    """What happened to one file of the selection."""

    ADDED = "added"
    ALREADY_PRESENT = "already_present"
    REMOVED = "removed"
    NOT_PRESENT = "not_present"
    FAILED = "failed"


CHANGED_OUTCOMES = frozenset({BulkTagOutcome.ADDED, BulkTagOutcome.REMOVED})


@dataclass(frozen=True)
class BulkTagResolution:
    """The batch's tag, and the id of it when this request created it (else None)."""

    tag: Tag | None
    created_tag_id: int | None = None


@dataclass(frozen=True)
class BulkTagResult:
    """One file's result."""

    outcome: BulkTagOutcome
    message: str
    error: str | None = None

    @property
    def success(self) -> bool:
        return self.outcome is not BulkTagOutcome.FAILED


def _failed(message: str, error: str) -> BulkTagResult:
    return BulkTagResult(BulkTagOutcome.FAILED, message, error)


def resolve_bulk_tag(
    db: Session,
    action: str,
    tag_name: str | None,
    *,
    user_id: int,
    organization_id: int | None,
) -> BulkTagResolution:
    """Find (or, for an add, create) the batch's tag in the request tenant.

    Removing never creates. Adding commits, so the tag survives whatever happens to the files.

    Raises:
        InvalidTagNameError: The name is missing or empty once cleaned.
    """
    cleaned = clean_tag_name(tag_name or "")
    normalized = normalize_tag_name(cleaned)
    if not normalized:
        raise InvalidTagNameError(TAG_NAME_REQUIRED)
    tag = lookup_existing_tag(db, normalized, cleaned, user_id, organization_id)
    if action == REMOVE_TAG_ACTION:
        return BulkTagResolution(tag)

    created = False
    if tag is None:
        tag, created = insert_tag_or_reread(
            db,
            cleaned,
            normalized,
            user_id=user_id,
            organization_id=organization_id,
            source=TAG_SOURCE_MANUAL,
        )
    tag_id = tag.id
    db.commit()
    return BulkTagResolution(tag, tag_id if created else None)


def _require_editor(
    db: Session, file_id: int, user_id: int, bypass: PlatformBypass
) -> BulkTagResult | None:
    """None when the caller may edit the file, else the refusal as this file's result."""
    if bypass.user_is_admin:
        media_file = db.get(MediaFile, file_id)
        if media_file is not None and bypass.allows(
            org_id=media_file.organization_id,
            owner_id=media_file.user_id,
            need="write",
            resource_type="media_file",
            resource_uuid=str(media_file.uuid),
        ):
            return None
    try:
        PermissionService.check_file_access(
            db, file_id, user_id, min_permission=REQUIRED_PERMISSION
        )
    except AccessDeniedError as exc:
        return _failed(str(exc.detail), PERMISSION_ERROR)
    return None


def _crosses_tenants(db: Session, file_id: int, tag: Tag) -> bool:
    """Whether adding the tag would put another organization's tag on this file."""
    if is_system_tag(tag):
        return False
    file_org = db.scalar(select(MediaFile.organization_id).where(MediaFile.id == file_id))
    return tag.organization_id != file_org


def _change(db: Session, file_id: int, tag: Tag, name: str, add: bool) -> BulkTagResult:
    """Attach or detach inside the caller's savepoint."""
    if add:
        if add_file_tag(db, file_id, tag.id):
            return BulkTagResult(BulkTagOutcome.ADDED, f"Tag '{name}' added")
        return BulkTagResult(BulkTagOutcome.ALREADY_PRESENT, f"File already carried tag '{name}'")
    if remove_file_tag(db, file_id, tag.id):
        return BulkTagResult(BulkTagOutcome.REMOVED, f"Tag '{name}' removed")
    return BulkTagResult(BulkTagOutcome.NOT_PRESENT, f"File did not carry tag '{name}'")


def apply_tag_to_file(
    db: Session,
    *,
    file_id: int,
    tag: Tag | None,
    add: bool,
    user_id: int,
    bypass: PlatformBypass = PlatformBypass.none(),
) -> BulkTagResult:
    """Attach or detach the tag on one file and commit that file's change.

    Never raises for a per-file problem: a refusal, a held file, a tenant mismatch or a
    database error comes back as a failed result and later files are still processed.
    """
    refusal = _require_editor(db, file_id, user_id, bypass)
    if refusal is not None:
        return refusal
    if tag is None:
        return BulkTagResult(BulkTagOutcome.NOT_PRESENT, "No such tag; nothing to remove")
    if add and _crosses_tenants(db, file_id, tag):
        return _failed(TENANT_MISMATCH_MESSAGE, TENANT_MISMATCH_ERROR)

    name = tag.name
    try:

        def change() -> BulkTagResult:
            outcome = _change(db, file_id, tag, name, add)
            db.flush()
            return outcome

        result = isolated(db, change)
    except Exception as exc:
        logger.exception("Tag change failed for file %s", file_id)
        return _failed(f"Tag change failed ({type(exc).__name__})", MUTATION_ERROR)
    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Committing the tag change failed for file %s", file_id)
        return _failed(f"Tag change failed ({type(exc).__name__})", MUTATION_ERROR)
    return result


def refresh_tagged_files(
    db: Session,
    changed_file_uuids: list[str],
    *,
    user_id: int,
    created_tag_id: int | None = None,
) -> list[int]:
    """Finish a batch: drop a tag the batch created but never used, then reindex.

    Args:
        db: Session.
        changed_file_uuids: Files whose tags changed.
        user_id: The caller, whose caches are dropped.
        created_tag_id: The tag the batch created, kept if any file or share references it.

    Returns:
        The internal ids of the changed files.
    """
    if created_tag_id is not None:
        unused = (
            ~select(FileTag.id).where(FileTag.tag_id == Tag.id).exists(),
            ~select(TagShare.id).where(TagShare.tag_id == Tag.id).exists(),
        )
        result = db.execute(
            delete(Tag).where(Tag.id == created_tag_id, *unused),
            execution_options={"synchronize_session": "fetch"},
        )
        db.commit()
        if getattr(result, "rowcount", 0):
            logger.info("Removed tag %s: the batch that created it changed no file", created_tag_id)

    ids = _file_ids(db, changed_file_uuids)
    return on_tags_changed(db, ids, user_id=user_id)


def _file_ids(db: Session, file_uuids: list[str]) -> list[int]:
    """Internal ids for public ids, in input order; unknown or malformed ids are skipped."""
    parsed: list[UUID] = []
    for raw in file_uuids:
        try:
            parsed.append(UUID(str(raw)))
        except ValueError:
            continue
    if not parsed:
        return []
    by_uuid = {
        row_uuid: row_id
        for row_uuid, row_id in db.execute(
            select(MediaFile.uuid, MediaFile.id).where(MediaFile.uuid.in_(parsed))
        )
    }
    return [by_uuid[u] for u in parsed if u in by_uuid]
