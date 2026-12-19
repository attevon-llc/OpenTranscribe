"""Media-file, organization and collection-share rows the API and unit suites seed.

Each suite used to carry its own copy of these inserts, differing only in a filename
prefix or one column. They live here once; a test that needs an unusual column passes it
as a keyword. The helpers commit (unless told not to), so the rows are visible inside the test savepoint.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from typing import Any

from app.core.enums import FileStatus
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.sharing import CollectionShare
from app.models.speaker import Speaker
from app.models.watch_source import WatchSource
from app.models.watch_source import WatchSourceFile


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


def add_collection(
    db,
    owner,
    media_files: MediaFile | Sequence[MediaFile] = (),
    *,
    name: str | None = None,
    organization_id: int | None = None,
    commit: bool = True,
) -> Collection:
    """A collection of ``owner`` holding ``media_files``, in ``organization_id`` or personal scope.

    With ``commit=False`` everything is only flushed, for tests that count or intercept commits.
    """
    files = [media_files] if isinstance(media_files, MediaFile) else list(media_files)
    collection = Collection(
        user_id=owner.id,
        organization_id=organization_id,
        name=name or f"collection-{uuid.uuid4().hex[:8]}",
    )
    db.add(collection)
    db.flush()
    db.add_all(
        CollectionMember(collection_id=collection.id, media_file_id=item.id) for item in files
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return collection


def grant_collection(
    db, collection: Collection, grantee, *, permission: str = "viewer"
) -> CollectionShare:
    """Share ``collection`` with the user ``grantee``, as the collection's owner."""
    share = CollectionShare(
        collection_id=collection.id,
        shared_by_id=collection.user_id,
        target_type="user",
        target_user_id=grantee.id,
        permission=permission,
    )
    db.add(share)
    db.flush()
    return share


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
    collection = add_collection(
        db,
        owner,
        files,
        name=f"shared-{uuid.uuid4().hex[:8]}",
        organization_id=files[0].organization_id,
    )
    grant_collection(db, collection, grantee, permission=permission)
    db.commit()
    return collection


def share_collection(db, collection, *, owner, with_user=None, with_group=None) -> None:
    """Share ``collection`` as viewer with a user or a group, as ``owner``."""
    db.add(
        CollectionShare(
            uuid=uuid.uuid4(),
            collection_id=collection.id,
            shared_by_id=owner.id,
            target_type="user" if with_user is not None else "group",
            target_user_id=with_user.id if with_user is not None else None,
            target_group_id=with_group.id if with_group is not None else None,
            permission="viewer",
        )
    )
    db.commit()


def add_collection_with(db, owner, media, *, name="Shared") -> Collection:
    """A committed collection of ``owner`` holding the one file ``media``."""
    collection = Collection(uuid=uuid.uuid4(), name=name, user_id=owner.id)
    db.add(collection)
    db.commit()
    db.add(CollectionMember(collection_id=collection.id, media_file_id=media.id))
    db.commit()
    return collection


def add_watch_source(
    db, owner_id: int, *, source_type: str = "local", commit: bool = True, **columns: Any
) -> WatchSource:
    """A watch source created by user ``owner_id``; ``columns`` overrides any default."""
    values: dict[str, Any] = {
        "uuid": uuid.uuid4(),
        "user_id": owner_id,
        "created_by": owner_id,
        "name": f"watch-{uuid.uuid4().hex[:8]}",
        "source_type": source_type,
    }
    if source_type == "local":
        values["local_path"] = f"pytest/{uuid.uuid4().hex[:8]}"
    values.update(columns)
    source = WatchSource(**values)
    db.add(source)
    if commit:
        db.commit()
        db.refresh(source)
    else:
        db.flush()
    return source


def add_titled_video(
    db,
    owner,
    *,
    title: str = "Recording",
    organization_id: int | None = None,
    quarantined: bool = False,
) -> MediaFile:
    """A completed ``.mp4`` named after ``title``, owned by ``owner``, optionally quarantined."""
    return add_media_file(
        db,
        owner.id,
        organization_id=organization_id,
        suffix="mp4",
        filename=f"{title}.mp4",
        title=title,
        content_type="video/mp4",
        file_size=1000,
        upload_time=dt.datetime.now(dt.UTC),
        is_quarantined=quarantined,
    )


def add_speaker_row(
    db,
    media_file: MediaFile,
    owner,
    *,
    display_name: str | None,
    name: str = "SPEAKER_00",
    verified: bool = True,
    commit: bool = True,
    **columns: Any,
) -> Speaker:
    """A speaker on ``media_file`` named ``display_name``, committed unless ``commit`` is false."""
    speaker = Speaker(
        uuid=uuid.uuid4(),
        user_id=owner.id,
        media_file_id=media_file.id,
        name=name,
        display_name=display_name,
        verified=verified,
        **columns,
    )
    db.add(speaker)
    if commit:
        db.commit()
        db.refresh(speaker)
    return speaker


def seed_speaker_files(
    db, owner, count: int, offset: int = 0, *, verified: bool, named: bool
) -> None:
    """``count`` titled videos from ``offset``, each with one speaker (named ``Person i`` if ``named``)."""
    for i in range(offset, offset + count):
        media = add_titled_video(db, owner, title=f"f{i}")
        add_speaker_row(
            db,
            media,
            owner,
            display_name=f"Person {i}" if named else None,
            verified=verified,
            commit=False,
        )
    db.commit()


def add_watch_tracking_row(db, source: WatchSource, filename: str) -> WatchSourceFile:
    """An ``importing`` tracking row for ``filename`` under ``source``, flushed only."""
    row = WatchSourceFile(
        uuid=uuid.uuid4(),
        watch_source_id=source.id,
        remote_path=f"/watch/{filename}",
        filename=filename,
        status="importing",
    )
    db.add(row)
    db.flush()
    return row


def add_flushed_mp4(db, owner, name: str) -> MediaFile:
    """An ``<name>.mp4`` row with the model's default status, flushed but not committed."""
    media_file = MediaFile(
        uuid=uuid.uuid4(),
        user_id=owner.id,
        filename=f"{name}.mp4",
        storage_path=f"test/{name}.mp4",
        content_type="video/mp4",
        file_size=1000,
    )
    db.add(media_file)
    db.flush()
    return media_file


def add_flushed_speaker(db, owner, media_file: MediaFile, name: str, **columns: Any) -> Speaker:
    """A speaker called ``name`` on ``media_file`` with the model defaults, flushed only."""
    speaker = Speaker(
        uuid=uuid.uuid4(), media_file_id=media_file.id, user_id=owner.id, name=name, **columns
    )
    db.add(speaker)
    db.flush()
    return speaker
