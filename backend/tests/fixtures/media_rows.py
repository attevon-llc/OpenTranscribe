"""Media-file, organization and collection-share rows the API and unit suites seed.

Each suite used to carry its own copy of these inserts, differing only in a filename
prefix or one column. They live here once; a test that needs an unusual column passes it
as a keyword. Every helper commits, so it is visible inside the test savepoint.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.core.enums import FileStatus
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.sharing import CollectionShare


def add_organization(db, prefix: str = "org") -> Organization:
    """A committed organization with a random name."""
    org = Organization(name=f"{prefix}-{uuid.uuid4().hex[:8]}")
    db.add(org)
    db.commit()
    db.refresh(org)
    return org


def add_media_file(
    db,
    owner,
    *,
    prefix: str = "file",
    organization_id: int | None = None,
    **columns: Any,
) -> MediaFile:
    """A committed, completed ``.wav`` row owned by ``owner``.

    ``columns`` overrides any default, so ``file_size=`` or ``status=`` are plain keywords.
    """
    file_uuid = uuid.uuid4()
    values: dict[str, Any] = {
        "uuid": file_uuid,
        "user_id": owner.id,
        "organization_id": organization_id,
        "filename": f"{prefix}_{file_uuid.hex[:8]}.wav",
        "storage_path": f"media/test/{file_uuid}.wav",
        "content_type": "audio/wav",
        "file_size": 1024,
        "status": FileStatus.COMPLETED,
    }
    values.update(columns)
    media_file = MediaFile(**values)
    db.add(media_file)
    db.commit()
    db.refresh(media_file)
    return media_file


def add_collection_share(
    db,
    owner,
    media_file: MediaFile,
    grantee,
    *,
    permission: str = "viewer",
) -> Collection:
    """Share ``media_file`` with ``grantee`` through a new one-file collection of ``owner``.

    The collection takes the file's organization, so the share stays inside one tenant.
    """
    collection = Collection(
        user_id=owner.id,
        organization_id=media_file.organization_id,
        name=f"shared-{uuid.uuid4().hex[:8]}",
    )
    db.add(collection)
    db.flush()
    db.add(CollectionMember(collection_id=collection.id, media_file_id=media_file.id))
    db.add(
        CollectionShare(
            collection_id=collection.id,
            shared_by_id=owner.id,
            target_type="user",
            target_user_id=grantee.id,
            permission=permission,
        )
    )
    db.commit()
    return collection
