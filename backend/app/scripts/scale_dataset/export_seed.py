"""``seed-export``: turn completed files on a stack into a seed bundle (plan 7.2).

Reads rows by keyset pages (``id > last ORDER BY id LIMIT n``, never ``OFFSET``), segments and
speakers for a whole page in one query each, and the search documents with ``helpers.scan`` (one
terms query per page). Raw SQL is allowed here: this is the dataset script's own module.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any

from opensearchpy import helpers
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import Engine

from app.scripts.scale_dataset.bundle import SeedDoc
from app.scripts.scale_dataset.bundle import SeedFile
from app.scripts.scale_dataset.bundle import SeedSegment
from app.scripts.scale_dataset.bundle import SeedSpeaker
from app.scripts.scale_dataset.bundle import write_bundle
from app.scripts.scale_dataset.dataset_files import core_sha
from app.scripts.scale_dataset.tables import SEED_FILE_COLUMNS

logger = logging.getLogger(__name__)
PAGE = 100
#: Fields a clone sets itself; exporting them would only be overwritten.
PER_CLONE_FIELDS = (
    "file_id", "file_uuid", "user_id", "organization_id", "tags", "collection_ids",
    "accessible_user_ids", "upload_time", "indexed_at", "embedding_space", "loadtest_dataset",
)  # fmt: skip
_FILES_SQL = text(
    "SELECT id, uuid, storage_path, " + ", ".join(f'"{c}"' for c in SEED_FILE_COLUMNS) + " "
    "FROM media_file WHERE status = 'completed' AND deleted_at IS NULL AND id > :last "
    "AND (CAST(:owner AS integer) IS NULL OR user_id = :owner) ORDER BY id LIMIT :n"
)


def _speakers(conn: Connection, ids: list[int]) -> dict[int, list[tuple[int, SeedSpeaker]]]:
    rows = conn.execute(
        text(
            "SELECT id, media_file_id, name, display_name FROM speaker WHERE media_file_id = ANY(:ids) ORDER BY id"
        ),
        {"ids": ids},
    )
    out: dict[int, list[tuple[int, SeedSpeaker]]] = {}
    for sid, fid, name, display in rows:
        out.setdefault(fid, []).append((sid, {"name": name, "display_name": display}))
    return out


def _segments(
    conn: Connection, ids: list[int], labels: dict[int, str]
) -> dict[int, list[SeedSegment]]:
    rows = conn.execute(
        text(
            "SELECT media_file_id, speaker_id, start_time, end_time, text, confidence, words "
            "FROM transcript_segment WHERE media_file_id = ANY(:ids) ORDER BY media_file_id, start_time, id"
        ),
        {"ids": ids},
    )
    out: dict[int, list[SeedSegment]] = {}
    for fid, sid, start, end, body, conf, words in rows:
        out.setdefault(fid, []).append(
            {
                "speaker": labels.get(sid),
                "start_time": start,
                "end_time": end,
                "text": body,
                "confidence": conf,
                "words": words,
            }
        )
    return out


def _docs(
    client: Any, index: str, uuids: list[str], labels: dict[int, str]
) -> dict[str, list[SeedDoc]]:
    out: dict[str, list[SeedDoc]] = {}
    hits = helpers.scan(
        client, index=index, query={"query": {"terms": {"file_uuid": uuids}}}, size=500
    )
    for hit in hits:
        src: dict[str, Any] = hit["_source"]
        file_uuid = src["file_uuid"]
        if not hit["_id"].startswith(file_uuid):
            raise ValueError(f"document id {hit['_id']!r} does not start with its file uuid")
        speaker = labels.get(src.pop("speaker_id", None) or -1)
        if speaker is not None:
            src["_speaker"] = speaker
        src.pop("profile_id", None)
        for key in PER_CLONE_FIELDS:
            src.pop(key, None)
        out.setdefault(file_uuid, []).append(
            {"suffix": hit["_id"][len(file_uuid) :], "source": src}
        )
    return out


def iter_seed_files(
    engine: Engine, client: Any, index: str, owner_id: int | None, limit: int
) -> Iterator[SeedFile]:  # fmt: skip
    """Completed files with their speakers, segments and search documents, by keyset pages."""
    last, seen = 0, 0
    while limit == 0 or seen < limit:
        with engine.connect() as conn:
            page = (
                conn.execute(_FILES_SQL, {"last": last, "owner": owner_id, "n": PAGE})
                .mappings()
                .all()
            )
            if not page:
                return
            ids = [r["id"] for r in page]
            speakers = _speakers(conn, ids)
            labels = {sid: s["name"] for lst in speakers.values() for sid, s in lst}
            segments = _segments(conn, ids, labels)
        docs = _docs(client, index, [str(r["uuid"]) for r in page], labels)
        for r in page:
            if limit and seen >= limit:
                return
            yield {
                "key": str(r["uuid"]),
                "columns": {c: r[c] for c in (*SEED_FILE_COLUMNS, "storage_path")},
                "speakers": [s for _, s in speakers.get(r["id"], [])],
                "segments": segments.get(r["id"], []),
                "docs": docs.get(str(r["uuid"]), []),
            }
            seen += 1
        last = ids[-1]


def export_from_stack(
    engine: Engine, client: Any, index: str, out: Path, name: str, *, owner_id: int | None = None,
    limit: int = 0, source: str = "stack", phrasebook: Path | None = None,
    shapes: dict[str, Any] | None = None,
) -> Path:  # fmt: skip
    """Write the bundle ``name`` under ``out`` from the stack's completed files."""
    files = list(iter_seed_files(engine, client, index, owner_id, limit))
    if not files:
        raise ValueError("no completed files with a transcript were found to export")
    first = next(
        (d["source"] for f in files for d in f["docs"] if d["source"].get("embedding")), None
    )
    meta = {
        "name": name, "source": source, "core_sha": core_sha(),
        "created_at": datetime.now(UTC).isoformat(),
        "embedding_model": first.get("embedding_model") if first else None,
        "embedding_dimension": len(first["embedding"]) if first else None,
    }  # fmt: skip
    return write_bundle(out / name, meta, files, phrasebook, shapes)
