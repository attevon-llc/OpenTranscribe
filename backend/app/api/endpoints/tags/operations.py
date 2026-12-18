"""Changing the tag vocabulary: impact preview, promote, rename, merge and delete."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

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
from app.api.hold_refusal import raise_hold_refusal
from app.db.base import get_db
from app.models.user import User
from app.schemas.tag import TagImpact
from app.schemas.tag import TagMergeRequest
from app.schemas.tag import TagMutationResult
from app.schemas.tag import TagPromoteRequest
from app.schemas.tag import TagRenameRequest
from app.services.access.platform_access import TenancyMode
from app.services.access.request_context import RequestContext
from app.services.holds.hold_guard import HoldRefusedError
from app.services.tags.tag_operations import TagMutations
from app.services.tags.tag_scope import TagWriteRights


@router.get("/impact", response_model=TagImpact)
def get_tag_impact(
    tag_uuids: list[UUID] = Query(..., min_length=1, description="The tags to measure."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> TagImpact:
    """How many files a rename, merge or delete of these tags would touch.

    Reports the files you can open and the deployment-wide total separately.
    """
    mutations = TagMutations(db, TagWriteRights.of(ctx))
    with _tag_errors():
        return mutations.preview(mutations.writable_ids(tag_uuids))


@router.post(
    "/promote", response_model=TagMutationResult, dependencies=[Depends(refuse_under_support_grant)]
)
def promote_tags_endpoint(
    payload: TagPromoteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> TagMutationResult:
    """Publish tags to the shared vocabulary every account sees.

    Same-named tags are folded into the published one: across every tenant in
    a single-tenant deployment, otherwise only within the tag's own tenant.
    """
    if not ctx.bypass.deployment_scope_writable:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only admin users can promote tags to the shared vocabulary"
        )
    mutations = TagMutations(db, TagWriteRights.of(ctx))
    with _hold_refusal(db, current_user, "tag_merge"), _tag_errors():
        return mutations.promote(
            mutations.writable_ids(payload.tag_uuids),
            across_tenants=ctx.bypass.mode is TenancyMode.SINGLE,
        )


@router.patch(
    "/{tag_uuid}",
    response_model=TagMutationResult,
    dependencies=[Depends(refuse_under_support_grant)],
)
def rename_tag_endpoint(
    tag_uuid: UUID,
    payload: TagRenameRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> TagMutationResult:
    """Rename a tag.

    When the new name already belongs to another tag nothing changes and
    ``requires_confirmation`` is set, with that tag and the files affected;
    repeat with ``confirm_merge`` to fold this tag into it.
    """
    mutations = TagMutations(db, TagWriteRights.of(ctx))
    with _hold_refusal(db, current_user, "tag_merge"), _tag_errors():
        (renamed,) = mutations.writable_ids([tag_uuid])
        return mutations.rename(renamed, payload.name, confirm_merge=payload.confirm_merge)


@router.post(
    "/{tag_uuid}/merge",
    response_model=TagMutationResult,
    dependencies=[Depends(refuse_under_support_grant)],
)
def merge_tags_endpoint(
    tag_uuid: UUID,
    payload: TagMergeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> TagMutationResult:
    """Fold the source tags into this tag; their files and grants move to it."""
    mutations = TagMutations(db, TagWriteRights.of(ctx))
    with _hold_refusal(db, current_user, "tag_merge"), _tag_errors():
        (target,) = mutations.writable_ids([tag_uuid])
        return mutations.merge(target, mutations.writable_ids(payload.source_uuids))


@router.delete(
    "", response_model=TagMutationResult, dependencies=[Depends(refuse_under_support_grant)]
)
def delete_tags_endpoint(
    tag_uuids: list[UUID] = Query(..., min_length=1, description="The tags to delete."),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> TagMutationResult:
    """Delete tags. Their files lose them and their share grants go too."""
    mutations = TagMutations(db, TagWriteRights.of(ctx))
    with _hold_refusal(db, current_user, "tag_delete"), _tag_errors():
        return mutations.delete(mutations.writable_ids(tag_uuids))


@contextmanager
def _hold_refusal(db: Session, actor: User, action: str) -> Iterator[None]:
    """Answer a change that would touch a held file with the hold's 409, recorded as ``action``."""
    try:
        yield
    except HoldRefusedError as exc:
        raise_hold_refusal(db, exc, actor=actor, action=action)
