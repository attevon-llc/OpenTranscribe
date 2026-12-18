"""Requesting, reading and presigning a privacy export (issues #1132, #796).

The state machine lives in ``services/privacy/export_queries`` (conditional ``UPDATE``s); this
module is what the routes call. Helpers never commit: the route commits, THEN dispatches the build
task, so the worker can never run before its row exists.
"""

from __future__ import annotations

import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING

from app.core.privacy_defaults import PRIVACY_EXPORT_OBJECT_PREFIX
from app.core.privacy_defaults import PRIVACY_EXPORT_RETENTION_HOURS_KEY
from app.core.privacy_defaults import PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY
from app.core.privacy_defaults import PRIVACY_EXPORT_URL_SECONDS
from app.models.privacy_export import PrivacyExport
from app.services.privacy import export_collect_queries
from app.services.privacy import export_queries
from app.services.privacy.settings_registry import read_privacy_settings
from app.services.privacy.settings_values import int_setting

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.user import User

ARCHIVE_CONTENT_TYPE = "application/zip"


class ExportError(Exception):
    """A refusal with a stable code (the route maps it to a status)."""

    def __init__(self, code: str, status: int = 409) -> None:
        """Carry the stable ``code`` and the HTTP ``status`` the route answers with."""
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class DownloadLink:
    """A short-lived presigned URL and the archive's own expiry."""

    url: str
    expires_at: datetime


def self_service_enabled(db: Session) -> bool:
    """Whether people may export their own data without an administrator."""
    return bool(read_privacy_settings(db).get(PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY))


def retention_hours(db: Session) -> int:
    """Hours a ready archive stays downloadable."""
    return int_setting(db, PRIVACY_EXPORT_RETENTION_HOURS_KEY)


def object_key(user_uuid: uuid_pkg.UUID | str, export_uuid: uuid_pkg.UUID | str) -> str:
    """Where an archive lives; ``s3.media.exports`` erasure deletes the whole ``<user>/`` prefix."""
    return f"{PRIVACY_EXPORT_OBJECT_PREFIX}{user_uuid}/{export_uuid}.zip"


def request_export(
    db: Session,
    *,
    user_id: int,
    scope: str,
    organization_id: int | None = None,
    speaker_profile_id: int | None = None,
    requested_by_user_id: int | None = None,
) -> tuple[PrivacyExport, bool]:
    """The active export of this person and scope, created when none is running.

    Returns ``(row, created)``; only a created row needs a build task dispatched.
    """
    return export_queries.insert_or_get_active(
        db,
        user_id=user_id,
        scope=scope,
        organization_id=organization_id,
        speaker_profile_id=speaker_profile_id,
        requested_by_user_id=requested_by_user_id,
    )


def download_link(export: PrivacyExport, *, now: datetime | None = None) -> DownloadLink:
    """A presigned download link for a ready archive.

    Raises:
        ExportError: ``export_not_ready`` (409) unless the archive is ``ready`` and unexpired.
    """
    import app.services.storage.presigned as presigned_minio_service

    moment = now or datetime.now(UTC)
    if (
        export.status != "ready"
        or not export.object_key
        or export.expires_at is None
        or export.expires_at <= moment
    ):
        raise ExportError("export_not_ready")
    url = presigned_minio_service.get_presigned_download_url(
        str(export.object_key),
        download_filename=f"opentranscribe-export-{export.uuid}.zip",
        content_type=ARCHIVE_CONTENT_TYPE,
        expires=PRIVACY_EXPORT_URL_SECONDS,
    )
    return DownloadLink(url=url, expires_at=moment + timedelta(seconds=PRIVACY_EXPORT_URL_SECONDS))


def request_for_person(
    db: Session,
    *,
    subject: User,
    scope: str,
    profile_uuid: uuid_pkg.UUID | None,
    organization_id: int | None,
    requested_by_user_id: int,
    self_service: bool,
) -> tuple[PrivacyExport, bool]:
    """Queue an export of ``subject``'s data, after the checks every entry point shares.

    Args:
        db: The request's session.
        subject: Whose data. Never a caller-supplied id: the route resolved it.
        scope: ``account``, ``profile`` or ``org_member``.
        profile_uuid: The subject's own profile, for ``profile``.
        organization_id: The organization an ``org_member`` export is limited to.
        requested_by_user_id: Who asked (the subject, or an administrator).
        self_service: The subject asked for themselves; refused while the switch is off.

    Raises:
        ExportError: ``export_disabled`` (409) for a self-service request while the setting is
            off; ``profile_not_found`` (404) for a profile that is not the subject's.
    """
    if self_service and not self_service_enabled(db):
        raise ExportError("export_disabled")
    profile_id: int | None = None
    if scope == "profile":
        profile = (
            export_collect_queries.owned_profile(db, profile_uuid, int(subject.id))
            if profile_uuid is not None
            else None
        )
        if profile is None:
            raise ExportError("profile_not_found", 404)
        profile_id = int(profile.id)
    return request_export(
        db,
        user_id=int(subject.id),
        scope=scope,
        organization_id=organization_id,
        speaker_profile_id=profile_id,
        requested_by_user_id=requested_by_user_id,
    )
