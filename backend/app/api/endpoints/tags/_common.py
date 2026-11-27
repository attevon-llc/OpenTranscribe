"""Shared pieces of the tag routes: the one router, write rights, and response building.

``crud``, ``discovery``, ``operations`` and ``sharing`` all register onto the router defined
here (see the package docstring for why it is one router). Reading and writing are separate
rights: any tag the caller can see may be listed, but only :class:`TagWriteRights` decides
what they may change, and a tag they may not change is answered as missing.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from fastapi import APIRouter
from fastapi import HTTPException
from fastapi import status
from sqlalchemy.orm import Session

from app.models.sharing import TagShare
from app.models.tag import Tag
from app.models.user import User
from app.schemas.tag import Tag as TagSchema
from app.schemas.tag import TagMutationResult
from app.schemas.tag import TagShareTarget
from app.services.request_context import RequestContext
from app.services.tag_operations import TAG_NOT_FOUND
from app.services.tag_operations import TAG_TENANT_MISMATCH as TENANT_MISMATCH
from app.services.tag_operations import TagMutationOutcome
from app.services.tag_operations import TagNotFoundError
from app.services.tag_operations import TagTenantMismatchError
from app.services.tag_scope import TagWriteRights
from app.services.tag_scope import tag_ownership
from app.services.tag_service import TAG_NAME_REQUIRED
from app.services.tag_service import InvalidTagNameError
from app.services.tag_service import tags_by_uuid

router = APIRouter()


def _write_rights(ctx: RequestContext, user_id: int) -> TagWriteRights:
    """What this request may change: nothing under a support grant, else by role and tenant."""
    return TagWriteRights(
        user_id=user_id,
        organization_id=ctx.org_id,
        can_write_system=ctx.bypass.deployment_scope_writable,
        is_org_admin=ctx.is_org_admin,
        refused=ctx.bypass.under_grant,
    )


def _writable_tag_ids(
    db: Session,
    tag_uuids: list[UUID],
    *,
    user_id: int,
    can_write_system: bool,
    organization_id: int | None,
    is_org_admin: bool = False,
) -> list[int]:
    """Internal ids for tags the caller may change, in request order.

    Raises:
        HTTPException: 404 for a tag that is unknown or not writable, so probing cannot tell
            another account's tags from missing ones.
    """
    rights = TagWriteRights(user_id, organization_id, can_write_system, is_org_admin)
    rows = tags_by_uuid(db, tag_uuids)
    ids: list[int] = []
    for tag_uuid in tag_uuids:
        tag = rows.get(tag_uuid)
        if tag is None or not rights.permits(tag):
            raise HTTPException(status.HTTP_404_NOT_FOUND, TAG_NOT_FOUND)
        ids.append(tag.id)
    return ids


def _writable_uuids(db: Session, tag_uuids: Iterable[UUID], rights: TagWriteRights) -> set[UUID]:
    """Which of these tags the caller may change, from one query."""
    return {
        tag_uuid for tag_uuid, tag in tags_by_uuid(db, tag_uuids).items() if rights.permits(tag)
    }


def _tag_response(tag: Tag, rights: TagWriteRights) -> TagSchema:
    """The wire shape of a tag as this caller sees it."""
    return TagSchema(
        uuid=tag.uuid,
        name=tag.name,
        source=tag.source,
        ownership=tag_ownership(tag, rights.user_id),
        can_write=rights.permits(tag),
    )


def _mutation_response(outcome: TagMutationOutcome, rights: TagWriteRights) -> TagMutationResult:
    """The wire shape of an operation's outcome, with its tag labelled for the caller."""
    result = TagMutationResult.model_validate(outcome)
    if outcome.tag is not None:
        result.tag = _tag_response(outcome.tag, rights)
    return result


def _person(user: User | None) -> str | None:
    if user is None:
        return None
    return user.full_name or user.email


def _share_target(share: TagShare) -> TagShareTarget:
    """One grant as the sharing screen shows it."""
    if share.target_type == "user":
        display_name = _person(share.target_user) or "user"
    else:
        display_name = share.target_group.name if share.target_group else "group"
    return TagShareTarget(
        uuid=share.uuid,
        target_type="user" if share.target_type == "user" else "group",
        display_name=display_name,
        shared_by=_person(share.shared_by_user),
    )


@contextmanager
def _tag_errors() -> Iterator[None]:
    """Translate the services' tag errors into their HTTP answers, never echoing their text."""
    try:
        yield
    except TagNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, TAG_NOT_FOUND) from None
    except TagTenantMismatchError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, TENANT_MISMATCH) from None
    except InvalidTagNameError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, TAG_NAME_REQUIRED) from None
