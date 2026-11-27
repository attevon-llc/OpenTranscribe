"""Media-file, organization and collection-share rows the API and unit suites seed.

Each suite used to carry its own copy of these inserts, differing only in a filename
prefix or one column. They live here once; a test that needs an unusual column passes it
as a keyword. The helpers commit (unless told not to), so the rows are visible inside the test savepoint.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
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
    owner_id: int,
    *,
    prefix: str = "file",
    organization_id: int | None = None,
    suffix: str = "wav",
    commit: bool = True,
    **columns: Any,
) -> MediaFile:
    """A completed ``.wav`` row owned by user ``owner_id``, committed unless ``commit`` is false.

    ``columns`` overrides any default, so ``file_size=`` or ``status=`` are plain keywords.
    With ``commit=False`` the row is only flushed, for tests that count or intercept commits.
    """
    file_uuid = uuid.uuid4()
    values: dict[str, Any] = {
        "uuid": file_uuid,
        "user_id": owner_id,
        "organization_id": organization_id,
        "filename": f"{prefix}_{file_uuid.hex[:8]}.{suffix}",
        "storage_path": f"media/test/{file_uuid}.{suffix}",
        "content_type": "audio/wav",
        "file_size": 1024,
        "status": FileStatus.COMPLETED,
    }
    values.update(columns)
    media_file = MediaFile(**values)
    db.add(media_file)
    if commit:
        db.commit()
        db.refresh(media_file)
    else:
        db.flush()
    return media_file


def add_collection_share(
    db,
    owner,
    media_files: MediaFile | Sequence[MediaFile],
    grantee,
    *,
    permission: str = "viewer",
) -> Collection:
    """Share one file, or several, with ``grantee`` through a new collection of ``owner``.

    The collection takes the first file's organization, so the share stays inside one tenant.
    """
    files = [media_files] if isinstance(media_files, MediaFile) else list(media_files)
    collection = Collection(
        user_id=owner.id,
        organization_id=files[0].organization_id,
        name=f"shared-{uuid.uuid4().hex[:8]}",
    )
    db.add(collection)
    db.flush()
    db.add_all(
        CollectionMember(collection_id=collection.id, media_file_id=item.id) for item in files
    )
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
