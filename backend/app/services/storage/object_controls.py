"""Object-level compliance controls: legal hold, the quarantine tag, and reported removal."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING
from typing import Literal

from minio import Minio
from minio.error import S3Error

from app.core.config import settings
from app.core.constants.storage import STORAGE_QUARANTINE_TAG_KEY
from app.services.storage import client as storage_client
from app.services.storage import storage_presign_identity
from app.services.storage.errors import STORAGE_UNAVAILABLE_ERRORS

if TYPE_CHECKING:
    from minio.commonconfig import Tags

logger = logging.getLogger(__name__)


def set_object_legal_hold(object_name: str, hold: bool) -> bool:
    """Set (or clear) an S3/MinIO object legal-hold — best-effort.

    A legal-hold prevents the object from being deleted/overwritten while the
    hold is active, regardless of retention period. It is the storage-plane
    mirror of ``MediaFile.legal_hold`` (the DB flag is the source of truth; this
    call is best-effort: object-lock must be enabled on the bucket at creation
    time, which the dev MinIO does not do, so this degrades gracefully).

    Args:
        object_name: Object key in the media bucket.
        hold: True to enable the legal-hold, False to disable it.

    Returns:
        True if the storage backend accepted the change, False if it was a
        no-op (object lock unavailable, object missing, or any S3 error). Never
        raises — the caller treats storage legal-hold as advisory.
    """
    try:
        if hold:
            storage_client.minio_client.enable_object_legal_hold(
                bucket_name=settings.MEDIA_BUCKET_NAME, object_name=object_name
            )
        else:
            storage_client.minio_client.disable_object_legal_hold(
                bucket_name=settings.MEDIA_BUCKET_NAME, object_name=object_name
            )
        return True
    except STORAGE_UNAVAILABLE_ERRORS as e:  # legal-hold is advisory; never break takedown
        logger.warning(
            f"Object legal-hold {'enable' if hold else 'disable'} unavailable for "
            f"{object_name} (bucket object-lock may be disabled): {e}",
            exc_info=True,
        )
        return False


#: The storage action each step of the quarantine tag read-modify-write needs. An
#: ``AccessDenied`` is reported against the step that raised it, so an operator is told
#: the exact IAM action the app identity is missing (on native S3 the role needs both).
TAG_READ_ACTION = "s3:GetObjectTagging"
TAG_WRITE_ACTION = "s3:PutObjectTagging"


@dataclasses.dataclass(frozen=True)
class QuarantineTagWrite:
    """What happened when one object's quarantine tag was written.

    Attributes:
        outcome: ``applied`` (storage accepted the change), ``removed`` (the object was
            deleted instead, see :func:`remove_object_reported`), ``absent`` (the object does
            not exist, so there is nothing a URL could serve) or ``failed`` (the object is NOT
            in the state that was asked for).
        error_code: The storage error code of a failure (``AccessDenied``, ...), else None.
        failed_action: The storage action that failed (:data:`TAG_READ_ACTION`,
            :data:`TAG_WRITE_ACTION`, :data:`DELETE_ACTION`, :data:`LIST_ACTION`), else None.
    """

    outcome: Literal["applied", "removed", "absent", "failed"]
    error_code: str | None = None
    failed_action: str | None = None

    @property
    def denied_action(self) -> str | None:
        """The storage action refused for lack of permission, if that is why it failed."""
        return self.failed_action if self.error_code == "AccessDenied" else None


def write_object_quarantine_tag(
    object_name: str,
    quarantined: bool,
    *,
    bucket_name: str | None = None,
    client: Minio | None = None,
) -> QuarantineTagWrite:
    """Set (or clear) the quarantine tag on one object and say exactly what happened.

    This is the storage-plane mechanism behind presigned-URL revocation on takedown (issue
    #907): the restricted presign identity's policy (``storage_presign_identity.
    build_presign_policy``) on MinIO, or the operator's bucket-policy Deny on S3, refuses
    ``s3:GetObject`` on any object carrying ``STORAGE_QUARANTINE_TAG_KEY=true``, so tagging an
    object revokes an already-minted presigned URL for it immediately.

    Object tags are REPLACED WHOLESALE by ``set_object_tags`` (not merged), so this is a
    read-modify-write that changes only the quarantine key. It uses the ROOT client, never
    the restricted presign identity: the identity a Deny is keyed on must not be able to clear
    its own key. The outcome is returned, never shrugged off: a refused write leaves every
    issued URL working, and on native S3 the usual cause is an identity without
    ``s3:GetObjectTagging`` / ``s3:PutObjectTagging``, so the failing action is reported.

    Args:
        object_name: Object key in the media bucket.
        quarantined: True to set the tag (revoke), False to remove it (restore).
        bucket_name: Bucket holding the object (defaults to the media bucket).
        client: Storage client to write with (defaults to the shared ``minio_client``; the
            live permission test passes a deliberately under-privileged identity).

    Returns:
        The outcome. Never raises.
    """
    storage = client or storage_client.minio_client
    bucket = bucket_name or settings.MEDIA_BUCKET_NAME
    action = "set" if quarantined else "clear"
    step = TAG_READ_ACTION
    try:
        # S3 has no conditional PutObjectTagging, so a concurrent writer (a release racing a
        # quarantine, a rendition finishing during a takedown) can land between the read and
        # the write. Read the tag back and redo the read-modify-write when the quarantine key
        # is not what this call asked for; the callers' convergence loop re-reads the DB too.
        for _attempt in range(_TAG_WRITE_ATTEMPTS):
            step = TAG_READ_ACTION
            new_tags = _tags_with_quarantine(
                storage.get_object_tags(bucket, object_name), quarantined
            )
            step = TAG_WRITE_ACTION
            storage.set_object_tags(bucket, object_name, new_tags)
            step = TAG_READ_ACTION
            if _carries_quarantine_tag(storage.get_object_tags(bucket, object_name)) == quarantined:
                return QuarantineTagWrite("applied")
        logger.warning(
            f"Quarantine tag {action} for {object_name} was overwritten by a concurrent writer"
        )
        return QuarantineTagWrite("failed", error_code="ConcurrentTagWrite", failed_action=step)
    except S3Error as e:
        if e.code == "NoSuchKey":
            return QuarantineTagWrite("absent")
        logger.warning(f"Quarantine tag {action} failed for {object_name} ({step}): {e}")
        return QuarantineTagWrite("failed", error_code=e.code, failed_action=step)
    except Exception as e:  # reported to the caller, never raised into a takedown
        logger.warning(
            f"Quarantine tag {action} failed for {object_name} ({step}): {e}", exc_info=True
        )
        return QuarantineTagWrite("failed", error_code=type(e).__name__, failed_action=step)


_TAG_WRITE_ATTEMPTS = 2


def _tags_with_quarantine(existing: Mapping[str, str] | None, quarantined: bool) -> Tags:
    """The object's tag set with only the quarantine key changed (tags are replaced whole)."""
    from minio.commonconfig import Tags

    new_tags = Tags.new_object_tags()
    if existing:
        for key, value in existing.items():
            if key != STORAGE_QUARANTINE_TAG_KEY:
                new_tags[key] = value
    if quarantined:
        new_tags[STORAGE_QUARANTINE_TAG_KEY] = storage_presign_identity.QUARANTINE_TAG_VALUE
    return new_tags


def _carries_quarantine_tag(tags: Tags | None) -> bool:
    return tags is not None and tags.get(STORAGE_QUARANTINE_TAG_KEY) == (
        storage_presign_identity.QUARANTINE_TAG_VALUE
    )


#: The storage action an object delete needs (reported by name when refused).
DELETE_ACTION = "s3:DeleteObject"
#: The storage action a prefix listing needs.
LIST_ACTION = "s3:ListBucket"


def remove_object_reported(
    bucket_name: str, object_name: str, *, client: Minio | None = None
) -> QuarantineTagWrite:
    """Delete one object and say what happened (``removed`` or ``failed``). Never raises.

    The takedown's way of revoking a REGENERABLE or ephemeral copy (a derived render, a
    bulk export): deleting it kills every URL issued for it, and nothing needs restoring
    on release because it is rebuilt on demand.
    """
    storage = client or storage_client.minio_client
    try:
        storage.remove_object(bucket_name, object_name)
        return QuarantineTagWrite("removed")
    except S3Error as e:
        if e.code == "NoSuchKey":
            return QuarantineTagWrite("absent")
        logger.warning(f"Could not delete {bucket_name}/{object_name}: {e}")
        return QuarantineTagWrite("failed", error_code=e.code, failed_action=DELETE_ACTION)
    except Exception as e:  # reported to the caller, never raised into a takedown
        logger.warning(f"Could not delete {bucket_name}/{object_name}: {e}", exc_info=True)
        return QuarantineTagWrite(
            "failed", error_code=type(e).__name__, failed_action=DELETE_ACTION
        )
