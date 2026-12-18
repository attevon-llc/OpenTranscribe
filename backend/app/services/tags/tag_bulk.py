"""One tag added to, or removed from, many files: the bulk rail's tag verbs.

A :class:`BulkTagger` resolves the batch's tag once (:meth:`BulkTagger.prepare`), changes
each file with its own permission check, savepoint and commit (:meth:`BulkTagger.apply`),
and finishes with one reindex (:meth:`BulkTagger.finish`). A file that fails never undoes
another file's change.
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

from app.core.constants.tags import TAG_SOURCE_MANUAL
from app.core.exceptions import AccessDeniedError
from app.db.savepoint import isolated
from app.models.media import MediaFile
from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.access.permission_service import PermissionService
from app.services.access.platform_bypass import PlatformBypass
from app.services.tags.tag_files import attach
from app.services.tags.tag_files import detach
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import is_system_tag
from app.services.tags.tag_service import TagChange
from app.services.tags.tag_service import TagName
from app.services.tags.tag_service import TagResolver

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
class BulkTagResult:
    """One file's answer: the outcome, a sentence for the person, and an error code on failure."""

    outcome: BulkTagOutcome
    message: str
    error: str | None = None

    @property
    def success(self) -> bool:
        return self.outcome is not BulkTagOutcome.FAILED

    @classmethod
    def failure(cls, message: str, error: str) -> BulkTagResult:
        return cls(BulkTagOutcome.FAILED, message, error)


def _crashed(kind: str) -> BulkTagResult:
    """A failure that names only the exception class: its text can quote internals."""
    return BulkTagResult.failure(f"Tag change failed ({kind})", MUTATION_ERROR)


class BulkTagger:
    """Applies one tag verb to a batch of files for one caller."""

    def __init__(self, db: Session, scope: TagScope, bypass: PlatformBypass) -> None:
        self.db = db
        self.scope = scope
        self.bypass = bypass
        self.tag: Tag | None = None
        self._created_tag_id: int | None = None

    def prepare(self, action: str, tag_name: str | None) -> None:
        """Find the batch's tag in the request tenant, creating it for an add.

        A removal never creates. An add commits the tag first, so it outlives whatever then
        happens to the files.

        Raises:
            InvalidTagNameError: The name is missing or empty once cleaned.
        """
        name = TagName.parse(tag_name)
        resolver = TagResolver(self.db, self.scope)
        self.tag = resolver.find(name)
        if action == REMOVE_TAG_ACTION:
            return
        if self.tag is None:
            self.tag, created = resolver.create(name, source=TAG_SOURCE_MANUAL)
            self._created_tag_id = self.tag.id if created else None
        self.db.commit()

    def _refusal(self, file_id: int) -> BulkTagResult | None:
        """None when the caller may edit the file's tags, else this file's failure."""
        if self.bypass.user_is_admin:
            media_file = self.db.get(MediaFile, file_id)
            if media_file is not None and self.bypass.allows(
                org_id=media_file.organization_id,
                owner_id=media_file.user_id,
                need="write",
                resource_type="media_file",
                resource_uuid=str(media_file.uuid),
            ):
                return None
        try:
            PermissionService.check_file_access(
                self.db, file_id, self.scope.user_id, min_permission=REQUIRED_PERMISSION
            )
        except AccessDeniedError as exc:
            return BulkTagResult.failure(str(exc.detail), PERMISSION_ERROR)
        return None

    def _foreign_to(self, file_id: int, tag: Tag) -> bool:
        """Whether ``tag`` is another organization's than the file's (system tags fit anywhere)."""
        if is_system_tag(tag):
            return False
        file_org = self.db.scalar(select(MediaFile.organization_id).where(MediaFile.id == file_id))
        return tag.organization_id != file_org

    def apply(self, file_id: int, *, add: bool) -> BulkTagResult:
        """Add or remove the batch's tag on one file and commit that file.

        Never raises for a per-file problem: a refusal, a held file, a tenant mismatch or a
        database error is this file's failed result, and the batch carries on.
        """
        refusal = self._refusal(file_id)
        if refusal is not None:
            return refusal
        tag = self.tag
        if tag is None:
            return BulkTagResult(BulkTagOutcome.NOT_PRESENT, "No such tag; nothing to remove")
        if add and self._foreign_to(file_id, tag):
            return BulkTagResult.failure(TENANT_MISMATCH_MESSAGE, TENANT_MISMATCH_ERROR)

        label = tag.name

        def change() -> BulkTagResult:
            if add and attach(self.db, file_id, tag.id, source=TAG_SOURCE_MANUAL):
                result = BulkTagResult(BulkTagOutcome.ADDED, f"Tag '{label}' added")
            elif add:
                result = BulkTagResult(
                    BulkTagOutcome.ALREADY_PRESENT, f"File already carried tag '{label}'"
                )
            elif detach(self.db, file_id, tag.id):
                result = BulkTagResult(BulkTagOutcome.REMOVED, f"Tag '{label}' removed")
            else:
                result = BulkTagResult(
                    BulkTagOutcome.NOT_PRESENT, f"File did not carry tag '{label}'"
                )
            self.db.flush()
            return result

        try:
            result = isolated(self.db, change)
        except Exception as exc:
            logger.exception("Tag change failed for file %s", file_id)
            return _crashed(type(exc).__name__)
        try:
            self.db.commit()
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.exception("Committing the tag change failed for file %s", file_id)
            return _crashed(type(exc).__name__)
        return result

    def finish(self, changed_file_uuids: list[str]) -> list[int]:
        """Close the batch: drop a tag it created but never used, then announce the changes.

        Returns:
            The internal ids of the changed files.
        """
        if self._created_tag_id is not None:
            self._drop_if_unused(self._created_tag_id)
        return TagChange(self._file_ids(changed_file_uuids), self.scope.user_id).announce(self.db)

    def _drop_if_unused(self, tag_id: int) -> None:
        on_a_file = select(FileTag.id).where(FileTag.tag_id == Tag.id).exists()
        shared = select(TagShare.id).where(TagShare.tag_id == Tag.id).exists()
        dropped = self.db.execute(
            delete(Tag).where(Tag.id == tag_id, ~on_a_file, ~shared),
            execution_options={"synchronize_session": "fetch"},
        )
        self.db.commit()
        if getattr(dropped, "rowcount", 0):
            logger.info("Removed tag %s: the batch that created it changed no file", tag_id)

    def _file_ids(self, file_uuids: list[str]) -> list[int]:
        """Internal ids for public ids, in input order; unknown or malformed ids are skipped."""
        wanted: list[UUID] = []
        for raw in file_uuids:
            try:
                wanted.append(UUID(str(raw)))
            except ValueError:
                continue
        if not wanted:
            return []
        known = dict(
            self.db.execute(select(MediaFile.uuid, MediaFile.id).where(MediaFile.uuid.in_(wanted)))
            .tuples()
            .all()
        )
        return [known[file_uuid] for file_uuid in wanted if file_uuid in known]
