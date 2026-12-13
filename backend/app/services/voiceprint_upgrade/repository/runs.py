"""The run row: create, read, state machine, progress, throttle, totals.

The one-open-run rule is the partial unique index ``uq_voiceprint_upgrade_run_open``; nothing in
Python enforces it. Never commits.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ARRAY
from sqlalchemy import BigInteger
from sqlalchemy import Text
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.voiceprint_upgrade import VoiceprintUpgradeRun
from app.services.voiceprint_upgrade.repository._common import to_json as _json
from app.services.voiceprint_upgrade.vocab import OPEN_STATES
from app.services.voiceprint_upgrade.vocab import LegacyKind
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import RunState
from app.services.voiceprint_upgrade.vocab import totals_paths
from app.services.voiceprint_upgrade.vocab import zero_totals

#: Every column of the run table, which are exactly the fields of :class:`RunRow`.
_RUN = VoiceprintUpgradeRun.__table__.c
_RUN_COLUMNS = tuple(_RUN)


@dataclass(frozen=True)
class RunRow:
    """A ``voiceprint_upgrade_run`` row. ``id`` is internal; ``uuid`` is the public key."""

    id: int
    uuid: str
    state: str
    pause_reason: str | None
    phase: str
    cursor: dict[str, Any]
    throttle_pct: int
    legacy_kind: str
    source_index: str
    started_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    totals: dict[str, Any]
    engine_fingerprint: dict[str, Any] | None
    started_by_user_id: int | None


def _run_row(row: Mapping[Any, Any]) -> RunRow:
    data = dict(row)
    data["uuid"] = str(data["uuid"])
    return RunRow(**data)


def open_run(db: Session) -> RunRow | None:
    """The one open run (``running``, ``paused``, ``stopped`` or ``verifying``), if any.

    Index: ``uq_voiceprint_upgrade_run_open`` (the table holds a handful of rows in its life).
    """
    stmt = select(*_RUN_COLUMNS).where(_RUN.state.in_(OPEN_STATES)).order_by(_RUN.id).limit(1)
    row = db.execute(stmt).mappings().first()
    return _run_row(row) if row else None


def latest_run(db: Session) -> RunRow | None:
    """The newest run in any state (the admin page and the banner read it after completion)."""
    row = db.execute(select(*_RUN_COLUMNS).order_by(_RUN.id.desc()).limit(1)).mappings().first()
    return _run_row(row) if row else None


def complete_run_exists(db: Session) -> bool:
    """Whether the upgrade has ever completed (boot detection then starts nothing).

    The table holds a handful of rows in its life, like :func:`latest_run`: no index is needed.
    """
    stmt = select(literal(True)).where(_RUN.state == RunState.COMPLETE.value).limit(1)
    return db.execute(stmt).first() is not None


def get_run(db: Session, run_uuid: str) -> RunRow | None:
    """A run by its public uuid (the key a Celery message carries)."""
    stmt = select(*_RUN_COLUMNS).where(_RUN.uuid == uuid_pkg.UUID(str(run_uuid)))
    row = db.execute(stmt).mappings().first()
    return _run_row(row) if row else None


def create_run_if_absent(
    db: Session,
    legacy_kind: LegacyKind,
    source_index: str,
    *,
    started_by_user_id: int | None = None,
) -> tuple[RunRow, bool]:
    """Create the run unless one is open; return ``(run, created)``.

    ``INSERT ... ON CONFLICT DO NOTHING`` against the one-open-run partial unique index, so two
    replicas booting together create exactly one: the loser waits for the winner's commit and
    reads its row.

    Args:
        db: Session; the caller commits.
        legacy_kind: ``v3`` (512-d) or ``v4`` (256-d), from the source index's dimension.
        source_index: The concrete legacy index the run reads (the alias already left it).
        started_by_user_id: The admin who started it; ``None`` when started at boot.
    """
    stmt = (
        pg_insert(VoiceprintUpgradeRun)
        .values(
            uuid=uuid_pkg.uuid4(),
            legacy_kind=LegacyKind(legacy_kind).value,
            source_index=source_index,
            totals=zero_totals(),
            started_by_user_id=started_by_user_id,
        )
        .on_conflict_do_nothing()
        .returning(*_RUN_COLUMNS)
    )
    row = db.execute(stmt).mappings().first()
    if row:
        return _run_row(row), True
    existing = open_run(db)
    if existing is None:  # the conflicting run closed between the two statements
        raise RuntimeError("voiceprint upgrade run insert conflicted but no run is open")
    return existing, False


def set_run_state(
    db: Session,
    run_id: int,
    state: RunState,
    *,
    pause_reason: str | None = None,
    expect: Sequence[RunState] | None = None,
) -> RunRow | None:
    """Move a run to ``state``; ``None`` when ``expect`` is given and the run is not in it.

    ``pause_reason`` is always written (``None`` clears it), ``finished_at`` is set when the run
    ends (``complete`` or ``failed``) and cleared otherwise, so the two cannot disagree with the
    state. The compare-and-set makes pause, resume and stop idempotent under a race.
    """
    target = RunState(state)
    ends = target in (RunState.COMPLETE, RunState.FAILED)
    stmt = (
        update(VoiceprintUpgradeRun)
        .where(_RUN.id == run_id)
        .values(
            state=target.value,
            pause_reason=pause_reason,
            finished_at=func.now() if ends else None,
            updated_at=func.now(),
        )
        .returning(*_RUN_COLUMNS)
        .execution_options(synchronize_session=False)
    )
    if expect is not None:
        stmt = stmt.where(_RUN.state.in_([RunState(s).value for s in expect]))
    row = db.execute(stmt).mappings().first()
    return _run_row(row) if row else None


def set_run_progress(db: Session, run_id: int, phase: Phase, cursor: Mapping[str, Any]) -> None:
    """Record the phase and the keyset cursor of the last finished unit (JSONB, never OFFSET)."""
    db.execute(
        text(
            "UPDATE voiceprint_upgrade_run SET phase = :phase, cursor = CAST(:cursor AS jsonb), "
            "updated_at = now() WHERE id = :id"
        ),
        {"id": run_id, "phase": Phase(phase).value, "cursor": _json(cursor)},
    )


def set_throttle(db: Session, run_id: int, throttle_pct: int) -> None:
    """Set the duty cycle (the CHECK allows 5 to 100)."""
    db.execute(
        text(
            "UPDATE voiceprint_upgrade_run SET throttle_pct = :pct, updated_at = now() "
            "WHERE id = :id"
        ),
        {"id": run_id, "pct": throttle_pct},
    )


def set_engine_fingerprint(db: Session, run_id: int, fingerprint: Mapping[str, Any]) -> None:
    """Store the engine's model fingerprint seen by the prepare step."""
    db.execute(
        text(
            "UPDATE voiceprint_upgrade_run SET engine_fingerprint = CAST(:fp AS jsonb), "
            "updated_at = now() WHERE id = :id"
        ),
        {"id": run_id, "fp": _json(fingerprint)},
    )


def replace_totals(db: Session, run_id: int, totals: Mapping[str, Any]) -> None:
    """Overwrite ``totals`` (prepare, and verify after it recounts the items)."""
    db.execute(
        text(
            "UPDATE voiceprint_upgrade_run SET totals = CAST(:totals AS jsonb), "
            "updated_at = now() WHERE id = :id"
        ),
        {"id": run_id, "totals": _json(totals)},
    )


def bump_totals(db: Session, run_id: int, delta: Mapping[str, int]) -> dict[str, Any]:
    """Add ``delta`` to ``totals`` in ONE atomic ``UPDATE`` and return the new totals.

    Keys are dotted paths from :func:`vocab.totals_paths` (``done``, ``by_phase.2.failed``);
    anything else raises ``ValueError``. Every path exists from creation (``zero_totals``), so
    ``jsonb_set`` never has to build a parent. The row lock serializes concurrent bumps and
    Read Committed re-reads ``totals`` after the lock, so no increment is lost.
    """
    allowed = totals_paths()
    unknown = sorted(set(delta) - allowed)
    if unknown:
        raise ValueError(f"unknown totals paths: {unknown}")
    if not delta:
        raise ValueError("bump_totals needs at least one delta")
    totals = _RUN.totals
    expr: Any = totals
    for path, amount in sorted(delta.items()):
        keys = literal(path.split("."), ARRAY(Text))
        current = func.coalesce(cast(totals.op("#>>", return_type=Text)(keys), BigInteger), 0)
        expr = func.jsonb_set(expr, keys, func.to_jsonb(current + int(amount)), True)
    stmt = (
        update(VoiceprintUpgradeRun)
        .where(_RUN.id == run_id)
        .values(totals=expr, updated_at=func.now())
        .returning(_RUN.totals)
        .execution_options(synchronize_session=False)
    )
    row = db.execute(stmt).first()
    return dict(row[0]) if row else {}
