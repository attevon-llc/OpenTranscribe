"""Give every media_file row that shares an original's object key its own copy.

Used when the v456 revision skipped ``uq_media_file_storage_path`` because several rows named one
``storage_path``. For each shared key the lowest-id row keeps it; every other row gets a
server-side copy under ``user_<uid>/file_<fid>/<filename>``, its ``storage_path`` is repointed
and its (derived, regenerable) ``playback_path`` is cleared. One commit per row, so an
interrupted run resumes. When nothing is left to split, the missing indexes are built.

A file under a legal hold or in quarantine is frozen as it stands, so its row is never repointed:
it keeps the original key (instead of the lowest id), and a second protected row in the same group
is left sharing it and counted in ``skipped_protected``. Re-run once the hold or quarantine ends.

Usage (inside a backend container)::

    python -m app.scripts.split_shared_storage_paths            # dry run: counts only
    python -m app.scripts.split_shared_storage_paths --apply    # copy, repoint, build indexes

Exit status: 0 clean / dry run, 3 some rows could not be split.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError

from app.scripts.cli_db import release_cli_statement_timeout
from app.scripts.split_shared_storage_paths_queries import filename_and_owner
from app.scripts.split_shared_storage_paths_queries import protected_ids
from app.scripts.split_shared_storage_paths_queries import repoint_unprotected

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


def _rows_to_split(ids: list[int], protected: set[int]) -> tuple[list[int], int]:
    """The rows of one shared-key group to repoint, and how many protected rows must keep sharing.

    The original key stays with the first protected row if there is one, else the lowest id.
    """
    held = [i for i in ids if i in protected]
    keeper = held[0] if held else ids[0]
    return [i for i in ids if i != keeper and i not in protected], max(len(held) - 1, 0)


def split_shared_storage_paths(*, apply: bool) -> dict[str, int]:
    """Split every shared ``storage_path`` group; return counts only."""
    from minio.commonconfig import CopySource

    from app.core.config import settings
    from app.db import object_key_indexes
    from app.db.session_utils import session_scope
    from app.services.storage.client import minio_client
    from app.utils.filename import get_safe_storage_filename

    report = {"groups": 0, "rows_to_split": 0, "split": 0, "failed": 0, "skipped_protected": 0}
    with session_scope() as db:
        groups = object_key_indexes.duplicate_groups(
            db.connection(), object_key_indexes.STORAGE_PATH
        )
        protected = protected_ids(db, [i for _, ids in groups for i in ids])
    plan = [(key, _rows_to_split(ids, protected)) for key, ids in groups]
    report["groups"] = len(groups)
    report["rows_to_split"] = sum(len(split) for _, (split, _) in plan)
    report["skipped_protected"] = sum(skipped for _, (_, skipped) in plan)
    if not apply:
        return report

    bucket = settings.MEDIA_BUCKET_NAME
    for key, (split, _) in plan:
        for file_id in split:
            try:
                with session_scope() as db:
                    filename, owner_id = filename_and_owner(db, file_id)
                name = str(filename or key.rsplit("/", 1)[-1])
                new_key = get_safe_storage_filename(name, owner_id, file_id)
                # The copy runs with no transaction open.
                minio_client.copy_object(bucket, new_key, CopySource(bucket, key))
                with session_scope() as db:
                    # Held or quarantined since the plan was read: leave the row as it stands.
                    updated = repoint_unprotected(db, file_id, new_key)
                    db.commit()
                if updated:
                    report["split"] += 1
                else:
                    report["skipped_protected"] += 1
            except Exception:
                logger.error("Could not split media_file %s from %s", file_id, key, exc_info=True)
                report["failed"] += 1

    try:
        with session_scope() as db:
            object_key_indexes.ensure_indexes(db.connection())
            db.commit()
    except SQLAlchemyError:
        logger.error("Could not build the object-key indexes", exc_info=True)
        report["failed"] += 1
    return report


def main(argv: list[str] | None = None) -> int:
    """Run the storage path split command; return the exit code."""
    parser = argparse.ArgumentParser(prog="split_shared_storage_paths", description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Copy and repoint (default: dry run).")
    args = parser.parse_args(argv)
    release_cli_statement_timeout()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    report = split_shared_storage_paths(apply=args.apply)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 3 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
