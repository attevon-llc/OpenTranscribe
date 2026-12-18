"""The deletes an erasure used to leave behind (issue #1353), run after the canonical destroy.

* the login-lockout record, keyed by the address, which named the subject for its whole TTL;
* ``temp/preprocess/<file uuid>/`` staging objects, every version;
* unfinished multipart uploads under the subject's prefixes (parts bill and never list as objects);
* the subject's keys on the media mirror destination (decision D2, erasure-only).

Each failure is appended to ``errors`` as a fixed sentence naming the class only, so the erasure
is PARTIAL rather than silently incomplete. Nothing here raises.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.erasure_receipt.types import Captured
from app.services.erasure_receipt.types import ErasureScope
from app.services.erasure_receipt.types import ResidueSweep
from app.services.erasure_receipt.types import avatar_prefixes
from app.services.erasure_receipt.types import live_archive_prefixes
from app.services.erasure_receipt.types import multipart_targets
from app.services.erasure_receipt.types import object_prefixes
from app.services.erasure_receipt.types import residue_sweeps
from app.utils.exception_log_safety import MessageFreeTracebackFilter

logger = logging.getLogger(__name__)
# Subject identifiers can sit in exception text: frames only.
logger.addFilter(MessageFreeTracebackFilter())


def _fail(errors: list[dict[str, Any]], stage: str, exc: Exception) -> None:
    errors.append({"stage": stage, "error": f"{stage} cleanup failed ({type(exc).__name__})"})


def erase_lockout(captured: Captured, errors: list[dict[str, Any]]) -> None:
    """Erase the login-lockout state and record what was removed."""
    if not captured.email:
        return
    try:
        from app.auth.lockout_admin import erase_identifier

        erase_identifier(captured.email)
    except Exception as e:  # per-store isolation boundary: recorded, never raised
        logger.exception("Erasure cleanup stage lockout failed")
        _fail(errors, "lockout", e)


def residue_keys(client: Any, bucket: str, sweep: ResidueSweep) -> set[str]:
    """Every key under ``sweep.prefix`` the sweep selects, including keys with only old versions."""
    return {
        str(obj.object_name)
        for obj in client.list_objects(
            bucket, prefix=sweep.prefix, recursive=True, include_version=True
        )
        if not getattr(obj, "is_dir", False) and sweep.selects(str(obj.object_name))
    }


def erase_object_prefixes(
    scope: ErasureScope, captured: Captured, errors: list[dict[str, Any]]
) -> None:
    """Remove every version of everything still under the subject's object prefixes.

    The canonical per-file destroy removes the objects it knows by name; this removes what it
    does not (``user_<uid>/youtube_<id>/`` thumbnails, a rendition an older version wrote, noncurrent
    versions of either). A file a legal hold keeps is never touched, and a user prefix is only
    removed whole when nothing under it survives the erasure (``Captured.whole_user_prefix``);
    otherwise every key under it except the surviving files' goes (``residue_sweeps``).
    """
    from app.core.config import settings
    from app.services.storage.client import minio_client
    from app.services.storage.storage_versions import remove_completely

    prefixes = [*object_prefixes(scope, captured), *avatar_prefixes(scope, captured)]
    for prefix in prefixes:
        try:
            remove_completely(minio_client, settings.MEDIA_BUCKET_NAME, prefix=prefix)
        except Exception as e:
            logger.exception("Erasure cleanup stage object_prefix failed")
            _fail(errors, "object_prefix", e)
    for sweep in residue_sweeps(scope, captured):
        try:
            bucket = settings.MEDIA_BUCKET_NAME
            remove_completely(minio_client, bucket, names=residue_keys(minio_client, bucket, sweep))
        except Exception as e:
            logger.exception("Erasure cleanup stage object_residue failed")
            _fail(errors, "object_residue", e)


def erase_exports(captured: Captured, errors: list[dict[str, Any]]) -> None:
    """Remove the subject's privacy export archives, every version (issue #1132).

    An entry of ``captured.export_targets`` ending in ``/`` is a prefix (an account erasure takes
    the user's whole ``exports/<user uuid>/``); any other entry is one archive key (an
    organization-member erasure takes only that organization's).
    """
    from app.core.config import settings
    from app.services.storage.client import minio_client
    from app.services.storage.storage_versions import remove_completely

    for target in captured.export_targets:
        try:
            if target.endswith("/"):
                remove_completely(minio_client, settings.MEDIA_BUCKET_NAME, prefix=target)
            else:
                remove_completely(minio_client, settings.MEDIA_BUCKET_NAME, names=[target])
        except Exception as e:
            logger.exception("Erasure cleanup stage export_archive failed")
            _fail(errors, "export_archive", e)


def erase_derived_cache(captured: Captured, errors: list[dict[str, Any]]) -> None:
    """Remove the regenerable derived cache of every erased file, every version.

    The canonical destroy removes the cache keys it can name from the filename; this removes the
    rest by prefix (``derived/<file id>_``), including masked variants an older policy left.
    """
    from app.core.config import settings
    from app.services.media.video_processing_service import VideoProcessingService
    from app.services.storage.client import minio_client
    from app.services.storage.storage_versions import remove_completely

    held = set(captured.held_file_ids)
    for file_id in captured.file_ids:
        if file_id in held:
            continue
        try:
            remove_completely(
                minio_client,
                settings.CACHE_BUCKET_NAME,
                prefix=f"{VideoProcessingService.DERIVED_CACHE_PREFIX}{file_id}_",
            )
        except Exception as e:
            logger.exception("Erasure cleanup stage derived_cache failed")
            _fail(errors, "derived_cache", e)


def erase_temp_objects(captured: Captured, errors: list[dict[str, Any]]) -> None:
    """Erase temporary objects of the scope and record what was removed."""
    from app.core.config import settings
    from app.services.storage.client import minio_client
    from app.services.storage.storage_versions import remove_completely
    from app.services.storage.temp_audio import TEMP_PREPROCESS_PREFIX

    for file_uuid in captured.file_uuids:
        try:
            remove_completely(
                minio_client,
                settings.MEDIA_BUCKET_NAME,
                prefix=f"{TEMP_PREPROCESS_PREFIX}/{file_uuid}/",
            )
        except Exception as e:
            logger.exception("Erasure cleanup stage temp_objects failed")
            _fail(errors, "temp_objects", e)


def erase_live_archives(captured: Captured, errors: list[dict[str, Any]]) -> None:
    """Remove every version of the live engine's archive of each erased file.

    The unfinished multipart uploads under the same prefixes are aborted by ``abort_multipart``.
    """
    from app.core.config import settings
    from app.services.storage.client import minio_client
    from app.services.storage.storage_versions import remove_completely

    for prefix in live_archive_prefixes(captured):
        try:
            remove_completely(minio_client, settings.MEDIA_BUCKET_NAME, prefix=prefix)
        except Exception as e:
            logger.exception("Erasure cleanup stage live_archive failed")
            _fail(errors, "live_archive", e)


def abort_multipart(scope: ErasureScope, captured: Captured, errors: list[dict[str, Any]]) -> None:
    """Abort the scope's open multipart uploads and record the result."""
    from app.core.config import settings
    from app.services.files.multipart_upload import abort_upload
    from app.services.storage.client import minio_client

    for prefix, selects in multipart_targets(scope, captured):
        try:
            listing = minio_client._list_multipart_uploads(  # the SDK exposes no public listing
                settings.MEDIA_BUCKET_NAME, prefix=prefix
            )
            for upload in listing.uploads or []:
                name = str(upload.object_name)
                if selects is not None and not selects(name):
                    continue
                if not abort_upload(name, str(upload.upload_id)):
                    raise RuntimeError("abort refused")
        except Exception as e:
            logger.exception("Erasure cleanup stage multipart failed")
            _fail(errors, "multipart", e)


def erase_mirror(scope: ErasureScope, captured: Captured, errors: list[dict[str, Any]]) -> None:
    """Erase the scope's media-mirror copies and record what was removed."""
    try:
        from app.services.privacy.media_mirror_erasure import erase_mirrored
        from app.services.privacy.media_mirror_erasure import erase_mirrored_selected

        erase_mirrored([*object_prefixes(scope, captured), *live_archive_prefixes(captured)])
        for sweep in residue_sweeps(scope, captured):
            erase_mirrored_selected(sweep.prefix, sweep.selects)
    except Exception as e:
        logger.exception("Erasure cleanup stage mirror failed")
        _fail(errors, "mirror", e)


def erase_extras(scope: ErasureScope, captured: Captured, errors: list[dict[str, Any]]) -> None:
    """Run every extra delete for ``scope``."""
    if scope.kind == "user":
        erase_lockout(captured, errors)
    erase_object_prefixes(scope, captured, errors)
    erase_exports(captured, errors)
    erase_derived_cache(captured, errors)
    erase_temp_objects(captured, errors)
    erase_live_archives(captured, errors)
    abort_multipart(scope, captured, errors)
    erase_mirror(scope, captured, errors)
