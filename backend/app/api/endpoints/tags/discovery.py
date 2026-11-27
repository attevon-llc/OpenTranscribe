"""Read-only questions about tags: collisions, a selection's tags, a tag's files."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import status
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.tags._common import _tag_response
from app.api.endpoints.tags._common import _writable_uuids
from app.api.endpoints.tags._common import _write_rights
from app.api.endpoints.tags._common import router
from app.db.base import get_db
from app.models.user import User
from app.schemas.tag import TagCollisionCluster
from app.schemas.tag import TagFileList
from app.schemas.tag import TaggedFile
from app.schemas.tag import TagOnSelection
from app.services.file_availability import unavailable_list_exempt
from app.services.formatting_service import FormattingService
from app.services.hidden_media_service import HIDDEN_MODE_PATTERN
from app.services.request_context import RequestContext
from app.services.tag_collisions import files_for_tag
from app.services.tag_collisions import find_tag_collisions
from app.services.tag_collisions import tags_on_files
from app.services.tag_operations import TAG_NOT_FOUND
from app.services.tag_scope import visible_tag_id
from app.services.uuid_helpers import get_file_by_uuid_with_permission


@router.get("/collisions", response_model=list[TagCollisionCluster])
def list_tag_collisions(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> list[TagCollisionCluster]:
    """Groups of tags whose names differ only by case, separators or spacing.

    Each group names the member a merge should keep, and lists similar but
    distinct names as suggestions. Repairs stale stored normalizations first.
    """
    caller_id = current_user.id
    rights = _write_rights(ctx, caller_id)
    found = find_tag_collisions(db, user_id=caller_id, organization_id=ctx.org_id)
    clusters = [
        TagCollisionCluster.model_validate(cluster, from_attributes=True) for cluster in found
    ]
    writable = _writable_uuids(
        db,
        [row.uuid for cluster in clusters for row in (*cluster.members, *cluster.suggestions)],
        rights,
    )
    for cluster in clusters:
        for row in (*cluster.members, *cluster.suggestions):
            row.can_write = row.uuid in writable
    return clusters


@router.get("/for-files", response_model=list[TagOnSelection])
def list_tags_on_files(
    file_uuids: list[UUID] = Query(
        ..., min_length=1, description="The selected files; repeat the parameter for each."
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> list[TagOnSelection]:
    """The tags a selection of files carries, and on how many of them.

    Any file in the selection you cannot open fails the whole request exactly
    like an unknown uuid.
    """
    caller_id = current_user.id
    rights = _write_rights(ctx, caller_id)
    file_ids = [
        get_file_by_uuid_with_permission(
            db,
            wanted,
            caller_id,
            bypass=ctx.bypass,
            organization_id=ctx.org_id,
            conceal_inaccessible=True,
        ).id
        for wanted in dict.fromkeys(file_uuids)
    ]
    rows = tags_on_files(db, file_ids, user_id=caller_id, organization_id=ctx.org_id)
    return [
        TagOnSelection(
            **_tag_response(tag, rights).model_dump(),
            file_count=count,
            selection_size=len(file_ids),
        )
        for tag, count in rows
    ]


@router.get("/{tag_uuid}/files", response_model=TagFileList)
def list_files_for_tag(
    tag_uuid: UUID,
    limit: int = Query(50, ge=1, le=200, description="Most files to return."),
    hidden: str = Query(
        "exclude",
        pattern=HIDDEN_MODE_PATTERN,
        description="Your hidden files: 'exclude' (default), 'include', or 'only' (issue #1102)",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> TagFileList:
    """Your accessible files that carry a tag, newest first, with the true total."""
    caller_id = current_user.id
    tag_id = visible_tag_id(db, tag_uuid, caller_id, ctx.org_id)
    if tag_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, TAG_NOT_FOUND)
    files, total = files_for_tag(
        db,
        tag_id,
        user_id=caller_id,
        organization_id=ctx.org_id,
        limit=limit,
        include_quarantined=unavailable_list_exempt(ctx.bypass),
        hidden=hidden,
    )
    return TagFileList(
        total=total,
        files=[
            TaggedFile(
                uuid=media_file.uuid,
                display_title=media_file.title or media_file.filename or str(media_file.uuid),
                status=getattr(media_file.status, "value", media_file.status),
                formatted_duration=FormattingService.format_duration(media_file.duration),
            )
            for media_file in files
        ],
    )
