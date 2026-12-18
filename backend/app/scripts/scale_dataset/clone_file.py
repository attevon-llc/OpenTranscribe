"""Clone one seed file into one user's library: rows, search documents and the manifest line.

Pure: no database or network. The same ``(dataset, user, k, seed file)`` always yields the same
rows, which is what the unit tests pin and what lets a count-only pass size the id reservation.
"""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timedelta
from typing import Any

from app.scripts.scale_dataset import jitter
from app.scripts.scale_dataset.bundle import SeedFile
from app.scripts.scale_dataset.ids import IdCursor
from app.scripts.scale_dataset.ids import clone_uuid
from app.scripts.scale_dataset.population import FilePlan
from app.scripts.scale_dataset.population import Population
from app.scripts.scale_dataset.population import rng
from app.scripts.scale_dataset.tables import SEED_FILE_COLUMNS

Row = tuple[Any, ...]
COMMENT_TEXTS = (
    "Follow up on this before the next review.",
    "Good point, worth sharing with the wider group.",
    "Check the numbers here against the latest report.",
    "Action item for me.",
    "Unclear, ask for the source.",
    "Great summary of the decision.",
)


@dataclass
class UserScope:
    """What a file needs to know about its owner: ids, org stamp and the owner's tags and collections."""

    n: int
    user_id: int
    organization_id: int | None
    tag_ids: dict[int, int]  # vocabulary index -> tag row id
    collection_ids: list[int]
    share_targets: dict[int, list[int]] = field(default_factory=dict)  # collection id -> user ids


@dataclass
class FileOut:
    """The product of cloning one file."""

    rows: dict[str, list[Row]]
    docs: list[tuple[str, dict[str, Any]]]  # (index document id, source)
    record: dict[str, Any]  # one files.jsonl line


def _naive_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=None)


def _doc_text_fields(src: dict[str, Any], names: dict[str, str], title: str) -> None:
    """Substitute clone names into the metadata strings of a search document, in place."""
    src["title"] = title
    for key in ("speaker",):
        if isinstance(src.get(key), str):
            src[key] = jitter.substitute(src[key], names)
    if isinstance(src.get("speakers"), list):
        src["speakers"] = [jitter.substitute(s, names) for s in src["speakers"]]


def _first_chunk_index(seed: SeedFile) -> int | None:
    best: tuple[int, int] | None = None
    for i, doc in enumerate(seed["docs"]):
        src = doc["source"]
        is_chunk = src.get("doc_type") in (None, "chunk") and "chunk_index" in src
        if is_chunk and (best is None or src["chunk_index"] < best[0]):
            best = (src["chunk_index"], i)
    return None if best is None else best[1]


def clone_file(
    pop: Population,
    dataset: str,
    seed: SeedFile,
    scope: UserScope,
    k: int,
    plan: FilePlan,
    cursor: IdCursor,
    *,
    tag_names: dict[int, str],
    collection_pick: int | None,
    media_status: str = "completed",
) -> FileOut:
    """Build every row and document of the ``k``-th file of ``scope``'s user."""
    key = f"{scope.n}.{k}"
    file_uuid = clone_uuid(dataset, "media_file", seed["key"], key)
    file_id = cursor.take("media_file")
    uploaded = _naive_utc(jitter.spread_time(pop, dataset, scope.n, k))
    canary = jitter.canary_phrase(dataset, str(file_uuid))
    names = jitter.entity_map(
        dataset, key, [s["display_name"] for s in seed["speakers"] if s["display_name"]]
    )
    cols = {c: copy.deepcopy(seed["columns"].get(c)) for c in SEED_FILE_COLUMNS}
    title = jitter.substitute(cols["title"] or "Recording", names)
    if cols["summary_data"] is not None:
        cols["summary_data"] = json.loads(
            jitter.substitute(json.dumps(cols["summary_data"]), names)
        )
    ext = "." + str(cols["filename"]).rsplit(".", 1)[-1] if "." in str(cols["filename"]) else ""
    storage_path = f"loadtest/{dataset}/{scope.n}/{file_uuid}{ext}"
    rows: dict[str, list[Row]] = {}

    def add(table: str, *values: Any) -> None:
        rows.setdefault(table, []).append(values)

    add(
        "media_file",
        file_id,
        file_uuid,
        scope.user_id,
        scope.organization_id,
        f"{dataset}-{key}{ext}",
        storage_path,
        uploaded,
        cols["duration"],
        cols["duration_source"],
        cols["file_size"] or 0,
        cols["content_type"] or "audio/mpeg",
        cols["language"],
        media_status,
        cols["summary_data"],
        cols["summary_status"],
        cols["media_format"],
        cols["codec"],
        cols["audio_channels"],
        cols["audio_sample_rate"],
        title,
        {"loadtest": dataset, "canary": canary, "seed_key": seed["key"]},
    )

    speaker_ids: dict[str, int] = {}
    for spk in seed["speakers"]:
        sid = cursor.take("speaker")
        speaker_ids[spk["name"]] = sid
        add(
            "speaker",
            sid,
            clone_uuid(dataset, "speaker", seed["key"], f"{key}.{spk['name']}"),
            scope.user_id,
            scope.organization_id,
            file_id,
            spk["name"],
            jitter.substitute(spk["display_name"], names) if spk["display_name"] else None,
            uploaded,
        )

    for i, seg in enumerate(seed["segments"]):
        text = jitter.clone_text(seg["text"], dataset, key, names)
        if i == 0:
            text = f"{text} {canary}."
        # Word timings are valid only for the text they came with; a changed segment drops them.
        words = seg["words"] if text == seg["text"] else None
        add(
            "transcript_segment",
            cursor.take("transcript_segment"),
            clone_uuid(dataset, "segment", seed["key"], f"{key}.{i}"),
            file_id,
            speaker_ids.get(seg["speaker"] or ""),
            seg["start_time"],
            seg["end_time"],
            text,
            False,
            seg["confidence"],
            words,
        )

    for vocab_idx in plan.tags:
        add(
            "file_tag",
            cursor.take("file_tag"),
            clone_uuid(dataset, "file_tag", seed["key"], f"{key}.{vocab_idx}"),
            file_id,
            scope.tag_ids[vocab_idx],
            "manual",
            uploaded,
        )

    coll_ids: list[int] = []
    if collection_pick is not None:
        coll = scope.collection_ids[collection_pick]
        coll_ids.append(coll)
        add(
            "collection_member",
            cursor.take("collection_member"),
            clone_uuid(dataset, "collection_member", seed["key"], key),
            coll,
            file_id,
            "manual",
            uploaded,
        )

    r = rng(dataset, "comments", scope.n, k)
    for j in range(plan.comments):
        add(
            "comment",
            cursor.take("comment"),
            clone_uuid(dataset, "comment", seed["key"], f"{key}.{j}"),
            file_id,
            scope.user_id,
            r.choice(COMMENT_TEXTS),
            round(r.uniform(0, cols["duration"] or 60), 2),
            uploaded + timedelta(hours=r.randrange(1, 72)),
        )

    accessible = sorted(
        {scope.user_id, *(u for c in coll_ids for u in scope.share_targets.get(c, []))}
    )
    tags = [tag_names[v] for v in plan.tags]
    docs = _clone_docs(seed, dataset, key, names, title, file_uuid, file_id, speaker_ids, canary)
    for _, src in docs:
        src.update(
            user_id=scope.user_id,
            tags=tags,
            collection_ids=coll_ids,
            accessible_user_ids=accessible,
            upload_time=uploaded.isoformat() + "Z",
            indexed_at=uploaded.isoformat() + "Z",
            loadtest_dataset=dataset,
        )
        if scope.organization_id is not None:
            src["organization_id"] = scope.organization_id
    record = {
        "file_uuid": str(file_uuid),
        "media_file_id": file_id,
        "user": scope.n,
        "seed_key": seed["key"],
        "canary": canary,
        "uploaded": uploaded.isoformat(),
        "segments": len(seed["segments"]),
        "docs": len(docs),
        "storage_path": storage_path,
        "seed_storage_path": seed["columns"].get("storage_path"),
    }
    return FileOut(rows, docs, record)


def _clone_docs(
    seed: SeedFile,
    dataset: str,
    key: str,
    names: dict[str, str],
    title: str,
    file_uuid: uuid.UUID,
    file_id: int,
    speaker_ids: dict[str, int],
    canary: str,
) -> list[tuple[str, dict[str, Any]]]:
    first = _first_chunk_index(seed)
    out: list[tuple[str, dict[str, Any]]] = []
    for i, doc in enumerate(seed["docs"]):
        src = copy.deepcopy(doc["source"])
        label = src.pop("_speaker", None)
        src.pop("profile_id", None)
        if label in speaker_ids:
            src["speaker_id"] = speaker_ids[label]
        src.update(file_id=file_id, file_uuid=str(file_uuid))
        _doc_text_fields(src, names, title)
        for fld in ("content", "embedding_text"):
            if isinstance(src.get(fld), str):
                src[fld] = jitter.clone_text(src[fld], dataset, key, names)
        if i == first:
            src["content"] = f"{src.get('content', '')} {canary}."
        if isinstance(src.get("embedding"), list):
            src["embedding"] = jitter.jitter_vector(
                src["embedding"], dataset, f"{key}:{doc['suffix']}"
            )
        out.append((f"{file_uuid}{doc['suffix']}", src))
    return out
