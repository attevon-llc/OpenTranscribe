"""Folding tags into one another: the step merge, rename-onto-a-name and promote share.

A fold moves everything the absorbed tags own (file associations, share grants, the
names watch sources store) onto the surviving tag and then deletes the absorbed rows.
Rows are locked in id order first, so two concurrent operations cannot deadlock.
Nothing here commits.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants.tags import TAG_SOURCE_AI_ACCEPTED
from app.core.constants.tags import TAG_SOURCE_AUTO_AI
from app.core.constants.tags import TAG_SOURCE_MANUAL
from app.models.sharing import TagShare
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.holds.hold_guard import assert_content_mutable
from app.services.tags.tag_scope import is_system_tag
from app.services.tags.tag_scope import tenant_key
from app.services.tags.tag_service import stored_normalized_name
from app.services.tags.tag_stored_names import rewrite_stored_tag_names

# How much a person stands behind an association; an unknown or missing origin counts as a
# person's own.
_ENDORSEMENT = {TAG_SOURCE_AUTO_AI: 0, TAG_SOURCE_AI_ACCEPTED: 1}
_PERSON = 2


def stronger_origin(kept: str | None, absorbed: str | None) -> str | None:
    """The origin a collapsed association keeps: the absorbed one only when strictly more human.

    A legacy association without an origin counts as manual, and is recorded as manual when
    it is the one that wins.
    """
    if _ENDORSEMENT.get(absorbed or "", _PERSON) > _ENDORSEMENT.get(kept or "", _PERSON):
        return absorbed or TAG_SOURCE_MANUAL
    return kept


def higher_confidence(kept: float | None, absorbed: float | None) -> float | None:
    """The larger of two confidences; a missing one never beats a number."""
    present = [value for value in (kept, absorbed) if value is not None]
    return max(present) if present else None


def lock_tags(db: Session, tag_ids: Iterable[int]) -> dict[int, Tag]:
    """Lock the rows in id order and return them by id; ids that no longer exist are absent.

    Pending changes are flushed first and loaded instances refreshed, so the rows returned
    are what is stored, including the caller's own unflushed edits.
    """
    ordered = sorted({int(tag_id) for tag_id in tag_ids})
    if not ordered:
        return {}
    db.flush()
    locking = (
        select(Tag)
        .where(Tag.id.in_(ordered))
        .order_by(Tag.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {row.id: row for row in db.scalars(locking)}


def files_carrying(db: Session, tag_ids: Iterable[int]) -> list[int]:
    """The files that carry any of the tags, each once, in association order."""
    wanted = list(tag_ids)
    if not wanted:
        return []
    links = select(FileTag.media_file_id).where(
        FileTag.tag_id.in_(wanted), FileTag.media_file_id.is_not(None)
    )
    carriers = db.scalars(links.order_by(FileTag.id))
    return list(dict.fromkeys(int(file_id) for file_id in carriers if file_id is not None))


def release_stored_names(db: Session, tags: list[Tag], replacement: str | None) -> None:
    """Rewrite the names watch sources store for tags about to disappear, tenant by tenant."""
    forms_by_tenant: dict[tuple[str] | tuple[str, int], set[str]] = {}
    for tag in tags:
        forms_by_tenant.setdefault(tenant_key(tag), set()).add(stored_normalized_name(tag))
    for tenant, forms in forms_by_tenant.items():
        rewrite_stored_tag_names(db, forms, replacement, tenant=tenant)


class _Fold:
    """One fold of ``absorbed`` into ``survivor``."""

    def __init__(self, db: Session, survivor: Tag, absorbed: list[Tag]) -> None:
        self.db = db
        self.survivor = survivor
        self.absorbed = absorbed
        self.absorbed_ids = [tag.id for tag in absorbed]

    def run(self) -> list[int]:
        changed = self._move_associations()
        self._move_grants()
        if self.survivor.source == TAG_SOURCE_AUTO_AI:
            self.survivor.source = TAG_SOURCE_AI_ACCEPTED  # folding into it is an endorsement
        release_stored_names(self.db, self.absorbed, self.survivor.name)
        for tag in self.absorbed:
            self.db.delete(tag)
        self.db.flush()
        return changed

    def _move_associations(self) -> list[int]:
        """Repoint the absorbed tags' associations; a file never ends up with two."""
        incoming = list(
            self.db.scalars(
                select(FileTag).where(FileTag.tag_id.in_(self.absorbed_ids)).order_by(FileTag.id)
            )
        )
        changed = list(
            dict.fromkeys(
                int(link.media_file_id) for link in incoming if link.media_file_id is not None
            )
        )
        assert_content_mutable(self.db, changed)

        holder: dict[int, FileTag] = {}
        if changed:
            existing = select(FileTag).where(
                FileTag.tag_id == self.survivor.id, FileTag.media_file_id.in_(changed)
            )
            holder = {
                int(link.media_file_id): link
                for link in self.db.scalars(existing)
                if link.media_file_id is not None
            }

        # Collapsed duplicates are deleted before anything moves, so the unique
        # (file, tag) pair never sees two rows at once.
        moving: list[FileTag] = []
        for link in incoming:
            file_id = int(link.media_file_id) if link.media_file_id is not None else None
            kept = holder.get(file_id) if file_id is not None else None
            if kept is None:
                moving.append(link)
                if file_id is not None:
                    holder[file_id] = link
                continue
            kept.source = stronger_origin(kept.source, link.source)
            kept.ai_confidence = higher_confidence(kept.ai_confidence, link.ai_confidence)
            self.db.delete(link)
        self.db.flush()
        for link in moving:
            link.tag_id = self.survivor.id
        self.db.flush()
        return changed

    def _move_grants(self) -> None:
        """Hand the absorbed tags' grants to the survivor, minus ones it already has."""
        if is_system_tag(self.survivor):
            return  # everyone sees a system tag; the absorbed grants go with their rows
        granted = {
            (share.target_user_id, share.target_group_id)
            for share in self.db.scalars(
                select(TagShare).where(TagShare.tag_id == self.survivor.id)
            )
        }
        incoming = select(TagShare).where(TagShare.tag_id.in_(self.absorbed_ids))
        for share in self.db.scalars(incoming.order_by(TagShare.id)):
            grantee = (share.target_user_id, share.target_group_id)
            owner_grant = share.target_user_id is not None and (
                share.target_user_id == self.survivor.user_id
            )
            if grantee in granted or owner_grant:
                continue
            share.tag_id = self.survivor.id
            granted.add(grantee)
        self.db.flush()


def fold(db: Session, survivor: Tag, absorbed: list[Tag]) -> list[int]:
    """Move what ``absorbed`` owns onto ``survivor`` and delete the absorbed rows (flush only).

    Returns:
        The files whose tag set changed.

    Raises:
        HoldRefusedError: A file to move is under a hold; nothing has changed yet.
    """
    return _Fold(db, survivor, absorbed).run()
