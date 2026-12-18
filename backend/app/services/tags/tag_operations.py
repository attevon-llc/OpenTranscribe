"""Changing the tag vocabulary: impact preview, merge, rename, delete, promote and sweep.

:class:`TagMutations` is bound to one request's :class:`TagWriteRights`. It authorizes the
tags a request names, runs the change, commits once, announces it (:class:`TagChange`) and
answers with the wire model. Moving rows between tags is :mod:`app.services.tags.tag_fold`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any
from typing import cast
from uuid import UUID

from sqlalchemy import CursorResult
from sqlalchemy import and_
from sqlalchemy import case
from sqlalchemy import delete
from sqlalchemy import distinct
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import OpenTranscribeError
from app.models.tag import FileTag
from app.models.tag import Tag
from app.schemas.tag import TagImpact
from app.schemas.tag import TagImpactEntry
from app.schemas.tag import TagMutationResult
from app.services.holds.hold_guard import assert_content_mutable
from app.services.tags.tag_fold import files_carrying
from app.services.tags.tag_fold import fold
from app.services.tags.tag_fold import lock_tags
from app.services.tags.tag_fold import release_stored_names
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import TagWriteRights
from app.services.tags.tag_scope import in_tenant
from app.services.tags.tag_scope import is_system_tag
from app.services.tags.tag_scope import system_tag
from app.services.tags.tag_scope import tenant_key
from app.services.tags.tag_scope_queries import openable_file_ids
from app.services.tags.tag_service import TagChange
from app.services.tags.tag_service import TagName
from app.services.tags.tag_service import TagResolver
from app.services.tags.tag_service import stored_normalized_name
from app.services.tags.tag_service_queries import tags_by_uuid
from app.services.tags.tag_stored_names import rewrite_stored_tag_names

logger = logging.getLogger(__name__)

TAG_NOT_FOUND = "Tag not found"
TAG_TENANT_MISMATCH = "Tags from different tenants cannot be merged"


class TagNotFoundError(OpenTranscribeError):
    """A named tag does not exist, is out of the caller's reach, or vanished meanwhile."""


class TagTenantMismatchError(OpenTranscribeError):
    """Tags of different tenants cannot be folded into one another."""


def _vocabulary_wide(tags: Iterable[Tag]) -> bool:
    return any(is_system_tag(tag) for tag in tags)


class TagMutations:
    """Every change to the vocabulary, for one caller.

    The ids each method takes come from :meth:`writable_ids`. Every change commits once and
    then announces the files whose tags changed.
    """

    def __init__(self, db: Session, rights: TagWriteRights) -> None:
        self.db = db
        self.rights = rights
        self.scope = rights.scope

    # --- authorizing and measuring ----------------------------------------------------------

    def writable_ids(self, tag_uuids: list[UUID]) -> list[int]:
        """Internal ids of the named tags, in request order, when the caller may change them.

        A support grant is not checked here: the write routes refuse it before they run.

        Raises:
            TagNotFoundError: A tag is unknown or out of reach; the two are not told apart, so
                probing cannot enumerate another account's tags.
        """
        rows = tags_by_uuid(self.db, tag_uuids)
        ids: list[int] = []
        for tag_uuid in tag_uuids:
            tag = rows.get(tag_uuid)
            if tag is None or not self.rights.reaches(tag):
                raise TagNotFoundError(TAG_NOT_FOUND)
            ids.append(tag.id)
        return ids

    def preview(self, tag_ids: Iterable[int]) -> TagImpact:
        """How many files each tag, and the tags together, would touch.

        Each entry counts the files the caller can open and the files overall; the totals
        count a file carrying several of the tags once. Entries follow ``tag_ids`` (repeats
        included); unknown ids are left out.
        """
        requested = [int(tag_id) for tag_id in tag_ids]
        if not requested:
            return TagImpact()
        measured = sorted(set(requested))
        openable = openable_file_ids(self.db, self.scope)
        reachable = func.count(
            distinct(case((FileTag.media_file_id.in_(openable), FileTag.media_file_id)))
        )
        overall = func.count(distinct(FileTag.media_file_id))
        linked = FileTag.media_file_id.is_not(None)

        per_tag = self.db.execute(
            select(Tag.id, Tag.uuid, Tag.name, reachable, overall)
            .select_from(Tag)
            .outerjoin(FileTag, and_(FileTag.tag_id == Tag.id, linked))
            .where(Tag.id.in_(measured))
            .group_by(Tag.id)
        )
        entries = {
            tag_id: TagImpactEntry(
                uuid=tag_uuid, name=name, accessible_file_count=mine, total_file_count=everyone
            )
            for tag_id, tag_uuid, name, mine, everyone in per_tag
        }
        mine_total, everyone_total = self.db.execute(
            select(reachable, overall).where(FileTag.tag_id.in_(measured), linked)
        ).one()
        return TagImpact(
            tags=[entries[tag_id] for tag_id in requested if tag_id in entries],
            accessible_file_count=mine_total,
            total_file_count=everyone_total,
        )

    def _result(self, impact: TagImpact, tag: Tag | None = None, **flags: Any) -> TagMutationResult:
        shown = self.rights.label(tag) if tag is not None else None
        return TagMutationResult(impact=impact, tag=shown, **flags)

    def _locked(self, tag_ids: list[int]) -> list[Tag]:
        rows = lock_tags(self.db, tag_ids)
        if any(tag_id not in rows for tag_id in tag_ids):
            raise TagNotFoundError(TAG_NOT_FOUND)
        return [rows[tag_id] for tag_id in tag_ids]

    def _commit(self, change: TagChange) -> None:
        self.db.commit()
        change.announce(self.db)

    # --- merge and rename -------------------------------------------------------------------

    def merge(self, target_id: int, source_ids: Iterable[int]) -> TagMutationResult:
        """Fold the sources into the target.

        Raises:
            TagNotFoundError: The target or a source vanished.
            TagTenantMismatchError: A source is another tenant's than a non-system target.
            HoldRefusedError: A file to move is under a hold.
        """
        sources = sorted({int(tag_id) for tag_id in source_ids} - {target_id})
        target, *absorbed = self._locked([target_id, *sources])
        if not is_system_tag(target) and any(
            tenant_key(tag) != tenant_key(target) for tag in absorbed
        ):
            raise TagTenantMismatchError(TAG_TENANT_MISMATCH)
        impact = self.preview(sources)
        if not absorbed:
            return self._result(impact, target)

        gone = [tag.uuid for tag in absorbed]
        wide = _vocabulary_wide([target, *absorbed])
        changed = fold(self.db, target, absorbed)
        self._commit(TagChange(changed, self.scope.user_id, wide))
        return self._result(impact, target, merged=True, deleted_uuids=gone)

    def _name_holder(self, tag: Tag, name: TagName) -> Tag | None:
        """Another tag of ``tag``'s own tenant that already answers to ``name``."""
        if is_system_tag(tag):
            return self._first_system_tag(name.form, besides=tag.id)
        owner = tag.user_id if tag.user_id is not None else self.scope.user_id
        return TagResolver(self.db, TagScope(owner, tag.organization_id)).find(name)

    def rename(self, tag_id: int, new_name: str, *, confirm_merge: bool) -> TagMutationResult:
        """Rename a tag, or fold it into the tag that already carries the new name.

        When another tag has the name, nothing changes unless ``confirm_merge``: the answer
        then has ``requires_confirmation`` set and names that tag.

        Raises:
            InvalidTagNameError: The new name is empty once cleaned.
            TagNotFoundError: The tag vanished.
        """
        name = TagName.parse(new_name)
        (tag,) = self._locked([tag_id])
        holder = self._name_holder(tag, name)
        if holder is not None and holder.id != tag.id:
            if confirm_merge:
                return self.merge(holder.id, [tag.id])
            return self._result(self.preview([tag.id]), holder, requires_confirmation=True)

        impact = self.preview([tag.id])
        changed = files_carrying(self.db, [tag.id])
        was_system = is_system_tag(tag)
        old_form = stored_normalized_name(tag)
        tag.name, tag.normalized_name = name.text, name.form
        rewrite_stored_tag_names(self.db, {old_form}, name.text, tenant=tenant_key(tag))
        self.db.flush()
        self._commit(TagChange(changed, self.scope.user_id, was_system))
        return self._result(impact, tag)

    # --- removing ---------------------------------------------------------------------------

    def delete(self, tag_ids: Iterable[int]) -> TagMutationResult:
        """Delete tags together with their associations and share grants.

        Raises:
            TagNotFoundError: A tag vanished.
            HoldRefusedError: A file losing a tag is under a hold.
        """
        ids = sorted({int(tag_id) for tag_id in tag_ids})
        if not ids:
            return self._result(TagImpact())
        doomed = self._locked(ids)
        impact = self.preview(ids)
        changed = files_carrying(self.db, ids)
        assert_content_mutable(self.db, changed)
        gone = [tag.uuid for tag in doomed]
        wide = _vocabulary_wide(doomed)
        release_stored_names(self.db, doomed, None)
        self.db.execute(delete(FileTag).where(FileTag.tag_id.in_(ids)))
        for tag in doomed:
            self.db.delete(tag)
        self._commit(TagChange(changed, self.scope.user_id, wide))
        return self._result(impact, deleted_uuids=gone)

    def sweep_unused(self, *, all_users: bool) -> int:
        """Delete tags no file carries anywhere; system tags always stay.

        "Unused" is measured across the deployment, not against the caller's files: a tag on
        a file its owner can no longer open still counts as used. Watch-source names are left
        as they are.

        Args:
            all_users: Every account's tags, instead of the caller's own in this tenant.

        Returns:
            How many tags were deleted.
        """
        carried = select(FileTag.id).where(FileTag.tag_id == Tag.id).exists()
        sweep = delete(Tag).where(~carried, ~system_tag())
        if not all_users:
            caller = self.scope
            sweep = sweep.where(
                Tag.user_id == caller.user_id, in_tenant(caller.user_id, caller.organization_id)
            )
        outcome = cast(
            "CursorResult[Any]",
            self.db.execute(sweep, execution_options={"synchronize_session": "fetch"}),
        )
        swept = int(outcome.rowcount or 0)
        if swept:
            self._commit(TagChange((), self.scope.user_id, all_users))
            logger.info("Deleted %d unused tags (all_users=%s)", swept, all_users)
        return swept

    # --- promotion --------------------------------------------------------------------------

    def _first_system_tag(self, form: str, *, besides: int) -> Tag | None:
        query = select(Tag).where(system_tag(), Tag.normalized_name == form, Tag.id != besides)
        return self.db.scalars(query.order_by(Tag.id).limit(1)).first()

    def _namesakes(self, tag: Tag, form: str, *, across_tenants: bool) -> list[int]:
        """Other tags with this folded name: everywhere, or only in ``tag``'s own tenant."""
        query = select(Tag.id).where(Tag.normalized_name == form, Tag.id != tag.id)
        if not across_tenants and tag.organization_id is not None:
            query = query.where(Tag.organization_id == tag.organization_id)
        elif not across_tenants:
            query = query.where(Tag.organization_id.is_(None), Tag.user_id == tag.user_id)
        return list(self.db.scalars(query.order_by(Tag.id)))

    def promote(self, tag_ids: Iterable[int], *, across_tenants: bool) -> TagMutationResult:
        """Publish tags to the shared vocabulary, folding same-named tags into the published one.

        A tag whose name the vocabulary already has is folded into that entry. Otherwise the
        tag itself loses its owner and tenant and its namesakes are folded into it: in every
        tenant, or only its own when ``across_tenants`` is False. One commit at the end.

        Raises:
            TagNotFoundError: A tag vanished.
            HoldRefusedError: A file to move is under a hold.
        """
        ids = sorted({int(tag_id) for tag_id in tag_ids})
        if not ids:
            return self._result(TagImpact())
        pending = [tag for tag in self._locked(ids) if not is_system_tag(tag)]
        if not pending:
            return self._result(self.preview(ids))

        impact = self.preview([tag.id for tag in pending])
        published: dict[str, Tag] = {}
        absorbed_uuids: dict[int, UUID] = {}
        changed: list[int] = []
        for tag in pending:
            if tag.id in absorbed_uuids:
                continue
            form = stored_normalized_name(tag)
            survivor = published.get(form) or self._first_system_tag(form, besides=tag.id)
            if survivor is not None:
                into = [tag.id]
            else:
                into = self._namesakes(tag, form, across_tenants=across_tenants)
                changed.extend(files_carrying(self.db, [tag.id]))
                tag.user_id, tag.organization_id = None, None
                survivor = tag
            published[form] = survivor
            if not into:
                continue
            group = lock_tags(self.db, [survivor.id, *into])
            if survivor.id not in group:
                raise TagNotFoundError(TAG_NOT_FOUND)
            absorbed = [group[tag_id] for tag_id in into if tag_id in group]
            absorbed_uuids.update({row.id: row.uuid for row in absorbed})
            changed.extend(fold(self.db, group[survivor.id], absorbed))

        self.db.flush()
        self._commit(TagChange(changed, self.scope.user_id, True))
        gone = [absorbed_uuids[tag_id] for tag_id in sorted(absorbed_uuids)]
        return self._result(impact, deleted_uuids=gone)
