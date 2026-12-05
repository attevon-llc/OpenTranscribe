"""What the admin and user API ask of the upgrade (signatures fixed by plan §5.2).

The handlers stay thin: progress, rate, ETA and the banner's audience are computed here. Each
action is a compare-and-set on the run row (idempotent under a race), committed here, and
``resume`` then enqueues one step by NAME (``celery_app.send_task``; services never import
tasks). The step's lease keeps a duplicate from running twice.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.celery import celery_app
from app.core.exceptions import ConflictError
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository.reviews import ReviewScope
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.vocab import OPEN_STATES
from app.services.voiceprint_upgrade.vocab import PHASE_NUMBERS
from app.services.voiceprint_upgrade.vocab import THROTTLE_MAX
from app.services.voiceprint_upgrade.vocab import THROTTLE_MIN
from app.services.voiceprint_upgrade.vocab import RunState

logger = logging.getLogger(__name__)

STEP_TASK = "voiceprint_upgrade.step"
#: The refusal of a maintenance action that would misread a half-filled ``speakers_v5``.
#: The SPA maps the code to ``speakers.recluster.blockedDuringUpgrade``.
UPGRADE_RUNNING_CODE = "voiceprint_upgrade_running"
UPGRADE_RUNNING_MESSAGE = (
    "Re-clustering is unavailable while the voiceprint upgrade is running. "
    "It is available again when the upgrade completes."
)
RATE_WINDOW = timedelta(minutes=15)
#: The banner stops this long after the run completed.
BANNER_AFTER_COMPLETE = timedelta(days=7)
_FINISHED = ("done", "skipped_media_missing", "skipped_privacy", "failed", "review")


class InvalidThrottleError(ValueError):
    """``pct`` outside 5..100 (the API answers 422 before calling, this is the backstop)."""


@dataclass(frozen=True)
class PhaseProgress:
    """Items finished and total for one item phase (1, 2, 3)."""

    phase: int
    done: int
    total: int


@dataclass(frozen=True)
class RunStatus:
    """The admin page's view of the newest run. ``state`` is ``none`` when there never was one."""

    state: str
    phase: str | None = None
    phases: tuple[PhaseProgress, ...] = ()
    rate_per_min: float = 0.0
    eta_s: int | None = None
    throttle_pct: int | None = None
    totals: dict[str, Any] | None = None
    pause_reason: str | None = None
    legacy_kind: str | None = None
    engine_fingerprint: dict[str, Any] | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class BannerStatus:
    """What every user's banner shows: the run's state, a percentage, their open reviews."""

    state: str
    percent: int
    my_open_reviews: int


def _finished(counters: dict[str, Any]) -> int:
    return sum(int(counters.get(key, 0)) for key in _FINISHED)


def _status_of(db: Session, run: RunRow | None) -> RunStatus:
    if run is None:
        return RunStatus(state="none")
    totals = run.totals or {}
    by_phase = totals.get("by_phase", {})
    phases = tuple(
        PhaseProgress(
            n,
            _finished(by_phase.get(str(n), {})),
            int(by_phase.get(str(n), {}).get("total", 0)),
        )
        for n in PHASE_NUMBERS
    )
    rate = 0.0
    eta: int | None = None
    if run.state in OPEN_STATES:
        since = datetime.now(UTC) - RATE_WINDOW
        rate = repo.done_since(db, run.id, since) / (RATE_WINDOW.total_seconds() / 60)
        remaining = int(totals.get("total", 0)) - _finished(totals)
        eta = int(remaining / rate * 60) if rate > 0 else None
    return RunStatus(
        state=run.state,
        phase=run.phase,
        phases=phases,
        rate_per_min=round(rate, 2),
        eta_s=eta,
        throttle_pct=run.throttle_pct,
        totals=totals,
        pause_reason=run.pause_reason,
        legacy_kind=run.legacy_kind,
        engine_fingerprint=run.engine_fingerprint,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


def status(db: Session) -> RunStatus:
    """The open run, else the newest one, else ``state = none``."""
    return _status_of(db, repo.open_run(db) or repo.latest_run(db))


def upgrade_in_progress(db: Session) -> bool:
    """The one predicate every maintenance guard uses: a run is open.

    While it is, ``speakers_v5`` holds only the profiles migrated so far, so a job that reads
    it as the whole library (the consistency repair, Re-cluster All) would act on a part.
    """
    return repo.open_run(db) is not None


def require_no_upgrade(db: Session) -> None:
    """Raise the 409 (a fixed code and sentence) while an upgrade run is open."""
    if upgrade_in_progress(db):
        raise ConflictError({"code": UPGRADE_RUNNING_CODE, "message": UPGRADE_RUNNING_MESSAGE})


def _transition(
    db: Session, target: RunState, expect: tuple[RunState, ...], user_id: int
) -> RunRow | None:
    run = repo.open_run(db)
    if run is None:
        return None
    moved = repo.set_run_state(db, run.id, target, expect=list(expect))
    db.commit()
    if moved is not None:
        logger.info("Voiceprint upgrade %s -> %s by user %s", run.uuid, target.value, user_id)
    return moved


def pause(db: Session, *, user_id: int) -> RunStatus:
    """Finish the file in flight, then schedule nothing more. Idempotent."""
    _transition(db, RunState.PAUSED, (RunState.RUNNING, RunState.VERIFYING), user_id)
    return status(db)


def stop(db: Session, *, user_id: int) -> RunStatus:
    """Stop now: a step past its engine call discards its results; items stay pending."""
    _transition(
        db, RunState.STOPPED, (RunState.RUNNING, RunState.VERIFYING, RunState.PAUSED), user_id
    )
    return status(db)


def resume(db: Session, *, user_id: int) -> RunStatus:
    """Continue from the cursor and enqueue one step (the lease turns a duplicate away)."""
    moved = _transition(db, RunState.RUNNING, (RunState.PAUSED, RunState.STOPPED), user_id)
    if moved is not None:
        celery_app.send_task(STEP_TASK, args=[moved.uuid])
    return status(db)


def set_throttle(db: Session, *, user_id: int, pct: int) -> RunStatus:
    """Set the run's duty cycle; it applies from the next step."""
    if not THROTTLE_MIN <= int(pct) <= THROTTLE_MAX:
        raise InvalidThrottleError(f"throttle must be {THROTTLE_MIN}..{THROTTLE_MAX}")
    run = repo.open_run(db)
    if run is not None:
        repo.set_throttle(db, run.id, int(pct))
        db.commit()
        logger.info("Voiceprint upgrade %s throttle %s%% by user %s", run.uuid, pct, user_id)
    return status(db)


def banner(db: Session, *, viewer: Any) -> BannerStatus:
    """The banner for ``viewer``: own reviews, plus the organizations they administer.

    ``viewer`` needs ``id`` and may carry ``admin_organization_ids`` (the org-admin scope the API
    resolves), or a whole ``review_scope`` (the API's, tenant included, so the banner counts
    exactly what the review list shows). ``state = none`` once the run completed more than seven
    days ago.
    """
    run = repo.open_run(db) or repo.latest_run(db)
    if run is None or (
        run.finished_at is not None and datetime.now(UTC) - run.finished_at > BANNER_AFTER_COMPLETE
    ):
        return BannerStatus("none", 0, 0)
    totals = run.totals or {}
    total = int(totals.get("total", 0))
    percent = (
        100
        if run.state == RunState.COMPLETE or total == 0
        else int(100 * _finished(totals) / total)
    )
    scope = getattr(viewer, "review_scope", None) or ReviewScope(
        owner_user_id=int(viewer.id),
        organization_ids=tuple(getattr(viewer, "admin_organization_ids", ()) or ()),
    )
    return BannerStatus(run.state, percent, repo.count_open_reviews(db, scope))
