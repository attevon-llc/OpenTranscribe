"""Shared pieces of the tag routes: the one router, tag authorization and error translation.

``crud``, ``discovery``, ``operations`` and ``sharing`` all register onto the router defined
here (see the package docstring for why it is one router). Reading and writing are separate
rights: any tag the caller can see may be listed, but only :class:`TagWriteRights` decides
what they may change, and a tag they may not change is answered as missing.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from fastapi import APIRouter
from fastapi import HTTPException
from fastapi import status
from sqlalchemy.orm import Session

from app.models.sharing import TagShare
from app.models.user import User
from app.schemas.tag import TagShareTarget
from app.services.access.request_context import RequestContext
from app.services.tags.tag_operations import TAG_NOT_FOUND
from app.services.tags.tag_operations import TAG_TENANT_MISMATCH as TENANT_MISMATCH
from app.services.tags.tag_operations import TagMutations
from app.services.tags.tag_operations import TagNotFoundError
from app.services.tags.tag_operations import TagTenantMismatchError
from app.services.tags.tag_scope import TagWriteRights
from app.services.tags.tag_service import TAG_NAME_REQUIRED
from app.services.tags.tag_service import InvalidTagNameError

router = APIRouter()


def _writable_tag_ids(db: Session, ctx: RequestContext, tag_uuids: list[UUID]) -> list[int]:
    """Internal ids for the named tags when the request may change them; else a 404."""
    with _tag_errors():
        return TagMutations(db, TagWriteRights.of(ctx)).writable_ids(tag_uuids)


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
