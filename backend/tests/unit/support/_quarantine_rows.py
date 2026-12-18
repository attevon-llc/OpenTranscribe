"""A user and a media file for the quarantine notification tests.

Three suites (``files/test_ws_event_file_wrapper.py``, ``takedown/test_notification_quarantine.py``,
``notifications/test_transcription_notifications_quarantine.py``) seed the same two rows; they
differ only in the user's email tag and full name.
"""

from __future__ import annotations

import uuid as uuid_pkg

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.user import User


def make_user(db, *, tag: str, full_name: str, admin: bool = False) -> User:
    """A committed user; ``tag`` keeps each suite's emails apart."""
    from app.core.security import get_password_hash

    uid = str(uuid_pkg.uuid4())[:8]
    user = User(
        email=f"{'admin' if admin else 'user'}_{tag}_{uid}@example.com",
        full_name=full_name,
        hashed_password=get_password_hash("password123"),
        is_active=True,
        is_superuser=admin,
        role="super_admin" if admin else "user",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def make_file(db, *, owner: User, quarantined: bool = False) -> MediaFile:
    """A committed, completed media file of ``owner``."""
    fuuid = uuid_pkg.uuid4()
    media_file = MediaFile(
        uuid=fuuid,
        filename=f"f_{str(fuuid)[:8]}.mp4",
        storage_path="",
        content_type="video/mp4",
        file_size=1000,
        user_id=owner.id,
        status=FileStatus.COMPLETED,
        is_quarantined=quarantined,
    )
    db.add(media_file)
    db.commit()
    db.refresh(media_file)
    return media_file
