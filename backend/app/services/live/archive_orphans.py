"""Remove live archives that no live session or file stands behind (issue #69).

Two roots (``archive_keys.py``): ``live-parts/<file uuid>/`` (the engine's segments, transient)
and ``live/<file uuid>/`` (the assembled recording, or a legacy multipart upload). Things that
leave a copy behind that nothing points at: an engine that keeps writing after the session was
revoked, one that died after the file was erased, a browser-backup recovery whose best-effort
discard failed, an assembly that deleted nothing. A revoked or erased session must never
reappear, so this sweep removes them.

Each root is judged on its own (``sweeper_queries``). A ``live/<file uuid>/`` prefix is **kept**
while its file exists and a live session of it is ``minted``, ``open`` or ``ending``, the file's
``storage_path`` is under the prefix (the archive is the file's recording), an assembly is pending
(the object may exist before it is attached), or the file is held. A ``live-parts/<file uuid>/``
prefix is kept for the same reasons except the ``storage_path`` one: once the recording is
attached, left-over parts are removed even though ``live/`` stays.

Safety, after ``tasks/storage_orphan_sweep_task.py``: with no ``media_file`` row at all the
sweep refuses (a database restored empty would make every archive an orphan), and a tick
removes at most ``max_removals`` prefixes. The session row is committed before its token is
minted, so a prefix listed before the database is asked can only belong to a row that already
exists; there is no window in which a new session's archive looks orphaned.

Listing: each root's prefixes (a listing, one entry per file) and the unfinished multipart uploads
under ``live/`` (an upload with no object yet). minio-py docs:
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
from dataclasses import field
from typing import TYPE_CHECKING

from app.services.live import archive_recovery
from app.services.live import sweeper_queries as sq
from app.services.live.archive_keys import ARCHIVE_ROOT
from app.services.live.archive_keys import PARTS_ROOT

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: File uuids asked of Postgres in one statement.
BATCH = 500
#: Prefixes removed in one tick at most; the next tick carries on.
MAX_REMOVALS = 200

SessionFactory = Callable[[], AbstractContextManager["Session"]]


@dataclass(frozen=True)
class Listed:
    """The file uuids found under each root."""

    assembled: set[uuid_pkg.UUID] = field(default_factory=set)
    parts: set[uuid_pkg.UUID] = field(default_factory=set)

    @property
    def empty(self) -> bool:
        """Whether nothing was found under either root."""
        return not (self.assembled or self.parts)


@dataclass
class OrphanReport:
    """What one tick did."""

    examined: int = 0
    removed: int = 0
    refused: bool = False


def file_uuid_of(key: str, root: str = ARCHIVE_ROOT) -> uuid_pkg.UUID | None:
    """The file uuid of a ``<root>/<uuid>/...`` key or prefix; ``None`` for anything else."""
    parts = key.split("/")
    if len(parts) < 2 or parts[0] != root:
        return None
    try:
        return uuid_pkg.UUID(parts[1])
    except ValueError:
        return None


def _uuids(keys: Iterable[str], root: str) -> set[uuid_pkg.UUID]:
    found = {file_uuid_of(k, root) for k in keys}
    return {u for u in found if u is not None}


def _names(root: str) -> list[str]:
    """One entry per file under ``<root>/`` (a non-recursive listing returns the prefixes)."""
    from app.core.config import settings
    from app.services.storage.minio_service import minio_client

    return [
        str(o.object_name)
        for o in minio_client.list_objects(settings.MEDIA_BUCKET_NAME, prefix=f"{root}/")
    ]


def listed_parts_uuids() -> set[uuid_pkg.UUID]:
    """Every file uuid with segments under ``live-parts/``.

    Raises:
        STORAGE_UNAVAILABLE_ERRORS: The bucket could not be listed (never read as "empty").
    """
    return _uuids(_names(PARTS_ROOT), PARTS_ROOT)


def listed_file_uuids() -> Listed:
    """Every file uuid with an object (or, under ``live/``, an unfinished upload) under each root.

    Raises:
        STORAGE_UNAVAILABLE_ERRORS: The bucket could not be listed (never read as "empty").
    """
    from app.services.files import multipart_upload

    assembled = _names(ARCHIVE_ROOT) + multipart_upload.incomplete_upload_keys(f"{ARCHIVE_ROOT}/")
    return Listed(_uuids(assembled, ARCHIVE_ROOT), listed_parts_uuids())


def sweep(
    factory: SessionFactory,
    *,
    list_uuids: Callable[[], Listed] = listed_file_uuids,
    discard_assembled: Callable[[str], None] = archive_recovery.discard_assembled,
    discard_parts: Callable[[str], None] = archive_recovery.discard_parts,
    batch: int = BATCH,
    max_removals: int = MAX_REMOVALS,
) -> OrphanReport:
    """One bounded pass: discard every listed prefix nothing keeps.

    Args:
        factory: Opens a database session.
        list_uuids: The file uuids found under each root.
        discard_assembled: Aborts a file's unfinished upload and deletes its ``live/`` object.
        discard_parts: Deletes a file's ``live-parts/`` segments.
        batch: File uuids per database statement.
        max_removals: Prefixes removed at most in this tick, both roots together.

    Returns:
        What was examined and removed, or that the sweep refused.
    """
    report = OrphanReport()
    listed = list_uuids()
    if listed.empty:
        return report
    with factory() as db:
        if not sq.any_media_file(db):
            logger.warning("Live archive sweep refused: no media_file rows at all")
            report.refused = True
            return report
    rounds = (
        (sorted(listed.assembled), sq.kept_archive_file_uuids, discard_assembled),
        (sorted(listed.parts), sq.kept_parts_file_uuids, discard_parts),
    )
    for uuids, kept_of, discard in rounds:
        for chunk in itertools.batched(uuids, batch):
            with factory() as db:
                kept = kept_of(db, list(chunk))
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
