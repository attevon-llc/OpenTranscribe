"""The admin CSV export of a run's skipped items or reviews, streamed page by page.

Columns are uuids, a status, a reason, a raw cosine and a time: no speaker or profile name, no
file title, no transcript text (plan §5.3). Pages come from ``repository.review_csv_page``
(keyset, bounded), so memory stays one page whatever the run's size, and each page is read in
its own short session (``_db.session_scope``): the request's session is closed before the
stream starts, so a slow download holds no pooled connection between pages (audit H4).
Every cell goes through ``utils/csv_safe`` (formula neutralisation) like every other export.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy.orm import Session

from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.vocab import CsvKind
from app.utils.csv_safe import render_csv

HEADER: tuple[str, ...] = (
    "speaker_uuid",
    "file_uuid",
    "status",
    "reason",
    "confidence",
    "created_at",
)
PAGE = 500


def newest_run_id(db: Session) -> int | None:
    """The run an export describes: the open one, else the newest."""
    run = repo.open_run(db) or repo.latest_run(db)
    return run.id if run is not None else None


def iter_csv(run_id: int | None, kind: CsvKind) -> Iterator[str]:
    """CSV text chunks: the header, then one chunk per page (a header alone when no run)."""
    yield render_csv(HEADER, [])
    if run_id is None:
        return
    after: int | None = None
    while True:
        with _db.session_scope() as db:
            page = repo.review_csv_page(db, run_id, kind, after, PAGE)
        body = render_csv(
            HEADER,
            (
                (
                    r.speaker_uuid,
                    r.media_file_uuid,
                    r.status,
                    r.reason,
                    r.confidence,
                    r.created_at.isoformat() if r.created_at else None,
                )
                for r in page.rows
            ),
        )
        # render_csv always writes a header line; only the first chunk keeps one.
        yield body.split("\r\n", 1)[1]
        if page.next_after is None:
            return
        after = page.next_after
