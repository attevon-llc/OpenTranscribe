"""Creating, listing, cleaning up and attaching tags."""

from __future__ import annotations

import logging
from typing import Any
from typing import Literal

from fastapi import Body
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import status
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.tags._common import _tag_errors
from app.api.endpoints.tags._common import router
from app.api.hold_refusal import refuse_if_frozen
from app.core.constants.tags import TAG_SOURCE_MANUAL
from app.core.exceptions import DomainError
from app.db.base import get_db
from app.models.user import User
from app.schemas.tag import Tag
from app.schemas.tag import TagBase
from app.schemas.tag import TagWithCount
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
from app.services.tags.tag_bulk import REQUIRED_PERMISSION
from app.services.tags.tag_catalog import TagCatalog
from app.services.tags.tag_files import attach
from app.services.tags.tag_files import detach
from app.services.tags.tag_files_queries import attached_tag_named
from app.services.tags.tag_operations import TAG_NOT_FOUND
from app.services.tags.tag_operations import TagMutations
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_scope import TagWriteRights
from app.services.tags.tag_service import TAG_NAME_REQUIRED
from app.services.tags.tag_service import TagChange
from app.services.tags.tag_service import TagResolver

logger = logging.getLogger(__name__)


@router.post("", response_model=Tag, dependencies=[Depends(refuse_under_support_grant)])
def create_tag(
    tag_in: TagBase,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> Tag:
    """Create a tag in the request tenant, or return the one the name already resolves to.

    Case, ``-``/``_`` and spacing variants resolve onto the existing tag; a
    merely similar name creates a new one. Names are clamped to 50 characters.
    """
    with _tag_errors():
        tag = TagResolver(db, TagScope.of(ctx)).resolve(tag_in.name)
    db.commit()
    db.refresh(tag)
    TagChange(actor_id=current_user.id).announce(db)
    return TagWriteRights.of(ctx).label(tag)


@router.get("", response_model=list[TagWithCount])
def list_tags(
    unused: bool = Query(False, description="Only tags on none of your accessible files."),
    colliding: bool = Query(
        False, description="Only tags whose name normalizes like another tag's."
    ),
    scope: Literal["all", "mine", "system", "shared_with_me"] = Query(
        "all", description="Narrow to one ownership kind."
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> list[Any]:
    """The tags you can see, most used first, with how many of your files carry each.

    The unfiltered personal list is served from a short-lived cache.
    """
    catalog = TagCatalog(db, TagWriteRights.of(ctx))
    return list(catalog.listing(unused=unused, colliding=colliding, kind=scope))


@router.get("/unused", response_model=list[Tag])
def list_unused_tags(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> list[Tag]:
    """Your tenant's tags and system tags that none of your accessible files carry."""
    return TagCatalog(db, TagWriteRights.of(ctx)).unused()


@router.delete(
    "/cleanup", response_model=dict[str, Any], dependencies=[Depends(refuse_under_support_grant)]
)
def cleanup_unused_tags(
    scope: Literal["mine", "all_users"] = Query(
        "mine", description="Your own tags in this workspace, or every account's."
    ),
    confirm: bool = Query(False, description="Required for scope=all_users."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Delete tags that no file carries. Admin only; system tags are always kept."""
    if not ctx.bypass.user_is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admin users can clean up unused tags")
    all_users = scope == "all_users"
    if all_users and not ctx.bypass.deployment_scope_writable:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Deployment-wide tag cleanup is not available to this account",
        )
    if all_users and not confirm:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Deployment-wide tag cleanup deletes other users' tags and cannot be undone. "
            "Retry with confirm=true, or use scope=mine.",
        )
    try:
        deleted = TagMutations(db, TagWriteRights.of(ctx)).sweep_unused(all_users=all_users)
    except (HTTPException, DomainError):
        raise
    except Exception:
        logger.exception("Cleaning up unused tags failed")
        db.rollback()
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "Could not clean up unused tags."
        ) from None
    return {
        "deleted_count": deleted,
        "scope": scope,
        "message": f"{deleted} unused tags deleted successfully",
    }


@router.post(
    "/files/{file_uuid}/tags",
    response_model=Tag,
    dependencies=[Depends(refuse_under_support_grant)],
)
def add_tag_to_file(
    file_uuid: str,
    tag_data: dict[str, Any] = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> Tag:
    """Attach a tag to a file by name, creating the tag in the file's tenant if needed.

    Needs editor rights on the file. A file you cannot open is answered like an
    unknown uuid. Attaching a tag the file already carries changes nothing.
    """
    media_file = get_file_by_uuid_with_permission(
        db,
        file_uuid,
        current_user.id,
        bypass=ctx.bypass,
        organization_id=ctx.org_id,
        min_permission=REQUIRED_PERMISSION,
        conceal_inaccessible=True,
    )
    target = int(media_file.id)
    refuse_if_frozen(db, target, actor=current_user, action="tag_add")
    if "name" not in tag_data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, TAG_NAME_REQUIRED)
    # The tag lives in the FILE's tenant; the caller is its owner if it gets created.
    file_scope = TagScope(current_user.id, media_file.organization_id)
    with _tag_errors():
        tag = TagResolver(db, file_scope).resolve(TagBase(name=tag_data["name"]).name)
    added = attach(db, target, tag.id, source=TAG_SOURCE_MANUAL)
    shown = TagWriteRights.of(ctx).label(tag)
    db.commit()
    if added:
        TagChange([target], current_user.id).announce(db)
    return shown


@router.delete(
    "/files/{file_uuid}/tags/{tag_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(refuse_under_support_grant)],
)
def remove_tag_from_file(
    file_uuid: str,
    tag_name: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> None:
    """Detach the tag with exactly this stored name from a file; the tag itself is kept.

    Needs editor rights on the file. A file you cannot open is answered like an
    unknown uuid.
    """
    media_file = get_file_by_uuid_with_permission(
        db,
        file_uuid,
        current_user.id,
        bypass=ctx.bypass,
        organization_id=ctx.org_id,
        min_permission=REQUIRED_PERMISSION,
        conceal_inaccessible=True,
    )
    target = int(media_file.id)
    refuse_if_frozen(db, target, actor=current_user, action="tag_remove")
    tag = attached_tag_named(db, target, tag_name)
    if tag is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, TAG_NOT_FOUND)
    logger.info("Detaching tag %s from file %s", tag.uuid, file_uuid)
    detach(db, target, tag.id)
    db.commit()
    TagChange([target], current_user.id).announce(db)
