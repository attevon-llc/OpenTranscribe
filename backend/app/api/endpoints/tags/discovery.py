"""Read-only questions about tags: collisions, a selection's tags, a tag's files."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends
from fastapi import Query
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.tags._common import _tag_errors
from app.api.endpoints.tags._common import router
from app.db.base import get_db
from app.models.user import User
from app.schemas.tag import Tag
from app.schemas.tag import TagCollisionCluster
from app.schemas.tag import TagFileList
from app.schemas.tag import TagOnSelection
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
from app.services.files.file_availability import unavailable_list_exempt
from app.services.files.hidden_media_service import HIDDEN_MODE_PATTERN
from app.services.tags.tag_catalog import TagCatalog
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import TagWriteRights
from app.services.tags.tag_service import TagResolver
from app.services.tags.tag_service import clean_tag_name

# A bound on the query string only; the name is cut to the stored length before it is compared.
SIMILAR_NAME_MAX_LENGTH = 500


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
    return TagCatalog(db, TagWriteRights.of(ctx)).collisions()


@router.get("/similar", response_model=Tag | None)
def find_similar_tag(
    name: str = Query(
        ...,
        min_length=1,
        max_length=SIMILAR_NAME_MAX_LENGTH,
        description="A tag name as typed; the name is cleaned the way a created tag's is.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> Tag | None:
    """The existing tag a typed name most likely means, or null.

    Looks only at tags the caller could attach (their tenant's and the shared vocabulary),
    in the order a name resolves onto them. A name that already folds onto a tag, or is a
    near miss of one, answers with that tag; a name with nothing alike answers null.
    """
    resolver = TagResolver(db, TagScope.of(ctx))
    found = resolver.closest(clean_tag_name(name))
    return None if found is None else TagWriteRights.of(ctx).label(found)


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
    selected = [
        get_file_by_uuid_with_permission(
            db,
            file_uuid,
            current_user.id,
            bypass=ctx.bypass,
            organization_id=ctx.org_id,
            conceal_inaccessible=True,
        ).id
        for file_uuid in dict.fromkeys(file_uuids)
    ]
    return TagCatalog(db, TagWriteRights.of(ctx)).on_files(selected)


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
    catalog = TagCatalog(db, TagWriteRights.of(ctx))
    with _tag_errors():
        return catalog.files_of(
            tag_uuid,
            limit=limit,
            include_quarantined=unavailable_list_exempt(ctx.bypass),
            hidden=hidden,
        )
