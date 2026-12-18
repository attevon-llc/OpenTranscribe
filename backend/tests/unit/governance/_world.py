"""Rows shared by the governance (holds, takedown, trash, audit, erasure receipt) plan tests."""

from __future__ import annotations

from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.content_hold import AUTHORITY_ORGANIZATION
from app.models.content_hold import SCOPE_FILE
from app.models.content_hold import ContentHold
from app.models.content_hold import ContentHoldFile
from tests.fixtures.tag_world import join
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

__all__ = [
    "Collection",
    "CollectionMember",
    "hold_file",
    "join",
    "make_file",
    "make_org",
    "make_user",
]


def hold_file(db, org, media_file, *, reason: str = "matter under review") -> ContentHold:
    """An unreleased organization hold covering ``media_file``."""
    hold = ContentHold(
        authority=AUTHORITY_ORGANIZATION,
        organization_id=org.id,
        scope=SCOPE_FILE,
        reason=reason,
    )
    db.add(hold)
    db.flush()
    db.add(ContentHoldFile(hold_id=hold.id, media_file_id=media_file.id))
    db.commit()
    return hold
