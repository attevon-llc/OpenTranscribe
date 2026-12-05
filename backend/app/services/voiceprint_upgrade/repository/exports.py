"""The admin CSV export: uuids, a status, a reason and a raw cosine; no names or text."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.voiceprint_upgrade.repository._common import page as _page
from app.services.voiceprint_upgrade.vocab import SKIPPED_STATUSES
from app.services.voiceprint_upgrade.vocab import CsvKind


@dataclass(frozen=True)
class CsvRow:
    """One exported line: uuids, a status, a reason and a raw cosine. No names, titles or text."""

    speaker_uuid: str
    media_file_uuid: str
    status: str
    reason: str | None
    confidence: float | None
    created_at: datetime


@dataclass(frozen=True)
class CsvPage:
    """A page of an export and the keyset to ask for the next one (``None`` at the end)."""

    rows: list[CsvRow]
    next_after: int | None


_SKIPPED_CSV = """
    SELECT i.speaker_id AS key, sp.uuid AS speaker_uuid, mf.uuid AS media_file_uuid,
           i.status, i.reason, i.quality AS confidence, i.updated_at AS created_at
    FROM voiceprint_upgrade_item i
    JOIN speaker sp ON sp.id = i.speaker_id JOIN media_file mf ON mf.id = i.media_file_id
    WHERE i.run_id = :run AND i.speaker_id > :after AND i.status = ANY(CAST(:statuses AS text[]))
    ORDER BY i.speaker_id LIMIT :limit
"""
_REVIEW_CSV = """
    SELECT r.id AS key, sp.uuid AS speaker_uuid, mf.uuid AS media_file_uuid,
           COALESCE(r.resolution, 'open') AS status, r.reason, r.confidence, r.created_at
    FROM speaker_identity_review r
    JOIN speaker sp ON sp.id = r.speaker_id JOIN media_file mf ON mf.id = r.media_file_id
    WHERE r.run_id = :run AND r.id > :after
    ORDER BY r.id LIMIT :limit
"""


def review_csv_page(
    db: Session, run_id: int, kind: CsvKind, after: int | None = None, limit: int = 500
) -> CsvPage:
    """One page of the admin export, keyset-paged (``after`` is the previous page's ``next_after``).

    ``skipped``: items that are skipped or failed, keyed on ``speaker_id``
    (``uq_voiceprint_upgrade_item_run_speaker``). ``review``: the run's reviews, keyed on
    ``id`` (``ix_speaker_identity_review_run``).
    """
    size = _page(limit)
    params: dict[str, Any] = {"run": run_id, "after": after or 0, "limit": size}
    if CsvKind(kind) is CsvKind.SKIPPED:
        sql = _SKIPPED_CSV
        params["statuses"] = [s.value for s in SKIPPED_STATUSES]
    else:
        sql = _REVIEW_CSV
    raw = db.execute(text(sql), params).mappings().all()
    rows = [
        CsvRow(
            str(r["speaker_uuid"]),
            str(r["media_file_uuid"]),
            str(r["status"]),
            r["reason"],
            r["confidence"],
            r["created_at"],
        )
        for r in raw
    ]
    return CsvPage(rows, int(raw[-1]["key"]) if len(raw) == size else None)
