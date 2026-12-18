"""The items: scope pages, the file claim with its keyset cursor, progress updates.

Never commits; every statement is set-based (``unnest``) and every page keyset-paged.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.voiceprint_upgrade.repository._common import rows_changed
from app.services.voiceprint_upgrade.vocab import ItemReason
from app.services.voiceprint_upgrade.vocab import ItemStatus


@dataclass(frozen=True)
class ItemPageCounts:
    """What one ``insert_items_page`` call did."""

    pending: int
    skipped_privacy: int
    #: Requested speakers that got no row: already an item of the run, or no longer a speaker.
    not_inserted: int


def scopes_of_speakers(db: Session, speaker_ids: Sequence[int]) -> list[tuple[int, int | None]]:
    """The distinct ``(owner_id, organization_id)`` scopes of a page of speakers.

    The scope step judges the privacy policy once per scope (a handful), then hands the denied
    ones to :func:`insert_items_page`.
    """
    rows = db.execute(
        text(
            "SELECT DISTINCT mf.user_id, mf.organization_id FROM speaker sp "
            "JOIN media_file mf ON mf.id = sp.media_file_id "
            "WHERE sp.id = ANY(CAST(:ids AS integer[]))"
        ),
        {"ids": list(speaker_ids)},
    ).all()
    return [(int(owner), int(org) if org is not None else None) for owner, org in rows]


_INSERT_ITEMS_SQL = text(
    """
    WITH req AS (SELECT DISTINCT i AS speaker_id FROM unnest(CAST(:ids AS integer[])) AS i),
    src AS (
        SELECT sp.id AS speaker_id, sp.media_file_id, mf.user_id, mf.organization_id,
               mf.voiceprint_consent,
               CASE WHEN sp.profile_id IS NULL THEN 3
                    WHEN sp.identity_source IN ('voiceprint', 'voiceprint_link') THEN 2
                    ELSE 1 END AS speaker_rank
        FROM req JOIN speaker sp ON sp.id = req.speaker_id
        JOIN media_file mf ON mf.id = sp.media_file_id
    ),
    judged AS (
        SELECT src.*,
               EXISTS (SELECT 1 FROM unnest(CAST(:denied_owner AS integer[]),
                                            CAST(:denied_org AS integer[])) AS d(u, o)
                       WHERE d.u = src.user_id AND d.o IS NOT DISTINCT FROM src.organization_id)
                   AS scope_denied
        FROM src
    ),
    ins AS (
        INSERT INTO voiceprint_upgrade_item
            (run_id, speaker_id, media_file_id, phase, file_order, status, reason)
        SELECT :run_id, speaker_id, media_file_id,
               min(speaker_rank) OVER (PARTITION BY media_file_id),
               -CAST(media_file_id AS bigint),
               CASE WHEN scope_denied OR voiceprint_consent = 'declined'
                    THEN 'skipped_privacy' ELSE 'pending' END,
               CASE WHEN scope_denied THEN 'policy_off'
                    WHEN voiceprint_consent = 'declined' THEN 'consent_declined' END
        FROM judged
        ON CONFLICT (run_id, speaker_id) DO NOTHING
        RETURNING status
    )
    SELECT status, count(*) FROM ins GROUP BY status
    """
)


def insert_items_page(
    db: Session,
    run_id: int,
    speaker_ids: Sequence[int],
    denied_scopes: Sequence[tuple[int, int | None]] = (),
) -> ItemPageCounts:
    """Insert one item per speaker of a page, in ONE statement (``INSERT ... SELECT unnest``).

    ``phase`` is the lowest rank of the page's speakers of the same file (1 linked by a human or
    ``identity_source`` NULL with a profile, 2 linked by a machine, 3 unlinked), so a file is
    embedded once with all of its speakers. A file whose speakers span two pages gets its phase
    made equal by :func:`harmonize_file_phases` after the last page. A speaker whose scope the
    policy denies, or whose file's consent is ``declined``, is recorded up front as
    ``skipped_privacy`` (reason ``policy_off`` / ``consent_declined``) and never embedded;
    everything else is ``pending``. Idempotent: an existing ``(run, speaker)`` is left alone.

    Args:
        db: Session; the caller commits.
        run_id: The run.
        speaker_ids: A page of speakers that have a document in the source legacy index.
        denied_scopes: ``(owner_id, organization_id)`` pairs the privacy policy forbids
            voiceprints for, judged per file owner (``privacy.migration_scope``'s rule).
    """
    ids = sorted({int(s) for s in speaker_ids})
    if not ids:
        return ItemPageCounts(0, 0, 0)
    rows = db.execute(
        _INSERT_ITEMS_SQL,
        {
            "run_id": run_id,
            "ids": ids,
            "denied_owner": [owner for owner, _ in denied_scopes],
            "denied_org": [org for _, org in denied_scopes],
        },
    ).all()
    counts = {str(status): int(n) for status, n in rows}
    pending = counts.get(ItemStatus.PENDING.value, 0)
    skipped = counts.get(ItemStatus.SKIPPED_PRIVACY.value, 0)
    return ItemPageCounts(pending, skipped, len(ids) - pending - skipped)


def harmonize_file_phases(db: Session, run_id: int) -> int:
    """Give every item of a file the file's lowest phase; return the items changed.

    Run once after the last scope page. Pages are cut by speaker id, so a file's speakers can
    land in two of them with a phase computed from half the file each.
    """
    result = db.execute(
        text(
            "UPDATE voiceprint_upgrade_item i SET phase = f.phase FROM ("
            "  SELECT media_file_id, min(phase) AS phase FROM voiceprint_upgrade_item "
            "  WHERE run_id = :run GROUP BY media_file_id HAVING min(phase) <> max(phase)"
            ") f WHERE i.run_id = :run AND i.media_file_id = f.media_file_id AND i.phase <> f.phase"
        ),
        {"run": run_id},
    )
    return rows_changed(result)


def item_status_counts(db: Session, run_id: int) -> dict[tuple[int, str], int]:
    """``{(phase, status): count}`` of a run's items (prepare's totals and verify's recount)."""
    rows = db.execute(
        text(
            "SELECT phase, status, count(*) FROM voiceprint_upgrade_item "
            "WHERE run_id = :run GROUP BY phase, status"
        ),
        {"run": run_id},
    ).all()
    return {(int(phase), str(status)): int(n) for phase, status, n in rows}


def done_since(db: Session, run_id: int, since: datetime) -> int:
    """Items finished at or after ``since`` (the 15-minute rate behind the ETA).

    Index: ``ix_voiceprint_upgrade_item_done_recent``.
    """
    return int(
        db.execute(
            text(
                "SELECT count(*) FROM voiceprint_upgrade_item "
                "WHERE run_id = :run AND status = 'done' AND updated_at >= :since"
            ),
            {"run": run_id, "since": since},
        ).scalar_one()
    )


@dataclass(frozen=True)
class Cursor:
    """The keyset position after a claimed file: ``(phase, file_order, speaker_id)``."""

    phase: int
    file_order: int
    speaker_id: int

    def to_json(self) -> dict[str, int]:
        """The cursor as JSON-safe data."""
        return {
            "phase": self.phase,
            "file_order": self.file_order,
            "speaker_id": self.speaker_id,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any] | None) -> Cursor | None:
        """The stored cursor, or ``None`` for ``{}`` (nothing claimed yet)."""
        if not raw or "file_order" not in raw:
            return None
        return cls(int(raw["phase"]), int(raw["file_order"]), int(raw["speaker_id"]))


@dataclass(frozen=True)
class ClaimedItem:
    """A pending item of the claimed file."""

    speaker_id: int
    speaker_uuid: str
    attempts: int


@dataclass(frozen=True)
class FileClaim:
    """The next file to embed and ALL of its pending items.

    ``cursor`` is the position to store once the file is done; ``wrapped`` says the claim came
    from a second pass over items the cursor had already passed (a transient failure left them
    pending), so ``claim_next_file`` returns ``None`` only when the phase has no pending item.
    """

    run_id: int
    phase: int
    media_file_id: int
    media_file_uuid: str
    file_order: int
    items: tuple[ClaimedItem, ...]
    cursor: Cursor
    wrapped: bool = False


_FIND_FILE = """
    SELECT i.media_file_id, i.file_order, mf.uuid AS media_file_uuid
    FROM voiceprint_upgrade_item i JOIN media_file mf ON mf.id = i.media_file_id
    WHERE i.run_id = :run AND i.status = 'pending' AND i.phase = :phase
    {after}
    ORDER BY i.file_order, i.speaker_id LIMIT 1
"""
_AFTER = "AND (i.file_order, i.speaker_id) > (:file_order, :speaker_id)"


def claim_next_file(
    db: Session, run_id: int, phase: int, after: Cursor | None = None
) -> FileClaim | None:
    """The next file with pending items in ``phase`` (newest first) and all of its pending items.

    Two statements: ``LIMIT 1`` on the cursor index
    (``ix_voiceprint_upgrade_item_cursor``: run, status, phase, file_order, speaker_id) for the
    file, then its pending items through ``ix_voiceprint_upgrade_item_media_file``.

    Args:
        db: Session.
        run_id: The run.
        phase: The item phase (1, 2 or 3) of the embed step being run.
        after: The cursor stored by the previous unit, or ``None`` at the start of the phase.
            When nothing is pending after it, the claim wraps to the start once, so a speaker
            left pending by a transient failure is retried before the phase is declared empty.
    """
    params: dict[str, Any] = {"run": run_id, "phase": phase}
    row = None
    if after is not None:
        row = (
            db.execute(
                text(_FIND_FILE.format(after=_AFTER)),
                {**params, "file_order": after.file_order, "speaker_id": after.speaker_id},
            )
            .mappings()
            .first()
        )
    wrapped = False
    if row is None:
        row = db.execute(text(_FIND_FILE.format(after="")), params).mappings().first()
        wrapped = after is not None and row is not None
    if row is None:
        return None
    items = db.execute(
        text(
            "SELECT i.speaker_id, sp.uuid AS speaker_uuid, i.attempts "
            "FROM voiceprint_upgrade_item i JOIN speaker sp ON sp.id = i.speaker_id "
            "WHERE i.run_id = :run AND i.media_file_id = :file AND i.status = 'pending' "
            "ORDER BY i.speaker_id"
        ),
        {"run": run_id, "file": row["media_file_id"]},
    ).all()
    claimed = tuple(ClaimedItem(int(s), str(u), int(a)) for s, u, a in items)
    return FileClaim(
        run_id=run_id,
        phase=phase,
        media_file_id=int(row["media_file_id"]),
        media_file_uuid=str(row["media_file_uuid"]),
        file_order=int(row["file_order"]),
        items=claimed,
        cursor=Cursor(
            phase, int(row["file_order"]), max((i.speaker_id for i in claimed), default=0)
        ),
        wrapped=wrapped,
    )


@dataclass(frozen=True)
class ItemUpdate:
    """One item's outcome. ``attempts_delta`` is added to ``attempts``."""

    speaker_id: int
    status: ItemStatus
    reason: ItemReason | None = None
    quality: float | None = None
    attempts_delta: int = 0


def mark_items(db: Session, run_id: int, updates: Sequence[ItemUpdate]) -> int:
    """Apply a batch of item outcomes in ONE ``UPDATE ... FROM unnest(...)``; return rows changed."""
    if not updates:
        return 0
    result = db.execute(
        text(
            "UPDATE voiceprint_upgrade_item AS i SET status = v.status, reason = v.reason, "
            "quality = v.quality, attempts = i.attempts + v.bump, updated_at = now() "
            "FROM unnest(CAST(:sids AS integer[]), CAST(:statuses AS text[]), "
            "CAST(:reasons AS text[]), CAST(:quals AS real[]), CAST(:bumps AS smallint[])) "
            "AS v(speaker_id, status, reason, quality, bump) "
            "WHERE i.run_id = :run AND i.speaker_id = v.speaker_id"
        ),
        {
            "run": run_id,
            "sids": [u.speaker_id for u in updates],
            "statuses": [ItemStatus(u.status).value for u in updates],
            "reasons": [ItemReason(u.reason).value if u.reason else None for u in updates],
            "quals": [u.quality for u in updates],
            "bumps": [u.attempts_delta for u in updates],
        },
    )
    return rows_changed(result)
