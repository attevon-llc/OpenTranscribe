"""Remove ``live/`` archives that no live session or file stands behind (issue #69).

The engine writes ``live/<file uuid>/audio.wav`` by multipart upload (``persist.rs``). Three
things can leave a copy behind that nothing points at: an engine that completes (or keeps)
its upload after the session was revoked, an engine that died after the file was erased, and a
browser-backup recovery whose best-effort discard failed. A revoked or erased session must
never reappear, so this sweep removes them.

A ``live/<file uuid>/`` prefix is **kept** while its file exists and either a live session of
that file is still ``minted``, ``open`` or ``ending`` (the engine is writing, or the sweeper
will finish it), the file's ``storage_path`` is under the prefix (the archive is the file's
recording), or the file is held (a hold freezes everything of the file). Everything else under ``live/`` is an orphan: its unfinished uploads are aborted and
its object deleted (``archive_recovery.discard_engine_archive``, the same discard the recovery
path uses).

Safety, after ``tasks/storage_orphan_sweep_task.py``: with no ``media_file`` row at all the
sweep refuses (a database restored empty would make every archive an orphan), and a tick
removes at most ``max_removals`` prefixes. The session row is committed before its token is
minted, so a prefix listed before the database is asked can only belong to a row that already
exists; there is no window in which a new session's archive looks orphaned.

Listing: the bucket's ``live/`` prefixes (a delimiter listing, one entry per file) and its
unfinished multipart uploads under ``live/`` (an upload with no object yet). minio-py docs:
https://min.io/docs/minio/linux/developers/python/API.html#list_objects
"""

from __future__ import annotations

import itertools
import logging
import uuid as uuid_pkg
from collections.abc import Callable
from collections.abc import Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.services.live import archive_recovery
from app.services.live import sweeper_queries as sq
from app.services.live.archive_keys import ARCHIVE_ROOT

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: File uuids asked of Postgres in one statement.
BATCH = 500
#: Prefixes removed in one tick at most; the next tick carries on.
MAX_REMOVALS = 200

SessionFactory = Callable[[], AbstractContextManager["Session"]]


@dataclass
class OrphanReport:
    """What one tick did."""

    examined: int = 0
    removed: int = 0
    refused: bool = False


def file_uuid_of(key: str) -> uuid_pkg.UUID | None:
    """The file uuid of a ``live/<uuid>/...`` key or prefix; ``None`` for anything else."""
    parts = key.split("/")
    if len(parts) < 2 or parts[0] != ARCHIVE_ROOT:
        return None
    try:
        return uuid_pkg.UUID(parts[1])
    except ValueError:
        return None


def listed_file_uuids() -> set[uuid_pkg.UUID]:
    """Every file uuid with an object or an unfinished upload under ``live/``.

    Raises:
        STORAGE_UNAVAILABLE_ERRORS: The bucket could not be listed (never read as "empty").
    """
    from app.core.config import settings
    from app.services import multipart_upload
    from app.services.minio_service import minio_client

    root = f"{ARCHIVE_ROOT}/"
    keys = [
        str(o.object_name)
        for o in minio_client.list_objects(settings.MEDIA_BUCKET_NAME, prefix=root)
    ]
    keys.extend(multipart_upload.incomplete_upload_keys(root))
    found = {file_uuid_of(k) for k in keys}
    return {u for u in found if u is not None}


def sweep(
    factory: SessionFactory,
    *,
    list_uuids: Callable[[], Iterable[uuid_pkg.UUID]] = listed_file_uuids,
    discard: Callable[[str], None] = archive_recovery.discard_engine_archive,
    batch: int = BATCH,
    max_removals: int = MAX_REMOVALS,
) -> OrphanReport:
    """One bounded pass: discard every listed ``live/`` prefix nothing keeps.

    Args:
        factory: Opens a database session.
        list_uuids: The file uuids found under ``live/``.
        discard: Aborts a file's archive uploads and deletes its object, by file uuid.
        batch: File uuids per database statement.
        max_removals: Prefixes removed at most in this tick.

    Returns:
        What was examined and removed, or that the sweep refused.
    """
    report = OrphanReport()
    listed = sorted(list_uuids())
    if not listed:
        return report
    with factory() as db:
        if not sq.any_media_file(db):
            logger.warning("Live archive sweep refused: no media_file rows at all")
            report.refused = True
            return report
    for chunk in itertools.batched(listed, batch):
        with factory() as db:
            kept = sq.kept_archive_file_uuids(db, list(chunk))
        report.examined += len(chunk)
        for file_uuid in chunk:
            if file_uuid in kept:
                continue
            if report.removed >= max_removals:
                return report
            discard(str(file_uuid))
            report.removed += 1
            logger.info("Removed the orphaned live archive of file %s", file_uuid)
    return report
