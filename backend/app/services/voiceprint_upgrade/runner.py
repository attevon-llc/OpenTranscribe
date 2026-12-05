"""One unit of a run: read the run row, dispatch its phase, decide when the next unit runs.

The Celery continuation (``tasks/voiceprint_upgrade/step.py``) calls :func:`run_one_step` and
re-enqueues itself with the returned countdown; the lease that keeps a run single-flight lives
there. A run that is not ``running`` (or ``verifying``) does nothing: pause and stop take effect
at the next unit, and a step already past its engine call checks for ``stopped`` before it
writes (``embed_phase``).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.catchup import run_catchup
from app.services.voiceprint_upgrade.embed_phase import run_embed_phase
from app.services.voiceprint_upgrade.finish import run_finish
from app.services.voiceprint_upgrade.finish import run_verify
from app.services.voiceprint_upgrade.rebuild import run_rebuild_clusters
from app.services.voiceprint_upgrade.rebuild import run_rebuild_profiles
from app.services.voiceprint_upgrade.rematch import run_rematch
from app.services.voiceprint_upgrade.repository.runs import RunRow
from app.services.voiceprint_upgrade.scope import run_prepare
from app.services.voiceprint_upgrade.step_types import Next
from app.services.voiceprint_upgrade.step_types import StepResult
from app.services.voiceprint_upgrade.step_types import pace_seconds
from app.services.voiceprint_upgrade.vocab import Phase
from app.services.voiceprint_upgrade.vocab import RunState

logger = logging.getLogger(__name__)

PHASES: dict[Phase, Callable[[RunRow], StepResult]] = {
    Phase.PREPARE: run_prepare,
    Phase.EMBED_1: run_embed_phase,
    Phase.REBUILD_PROFILES_1: run_rebuild_profiles,
    Phase.EMBED_2: run_embed_phase,
    Phase.REBUILD_PROFILES_2: run_rebuild_profiles,
    Phase.EMBED_3: run_embed_phase,
    Phase.REBUILD_CLUSTERS: run_rebuild_clusters,
    Phase.REMATCH: run_rematch,
    Phase.CATCHUP: run_catchup,
    Phase.VERIFY: run_verify,
    Phase.FINISH: run_finish,
}

#: States in which a step does work.
ACTIVE_STATES = (RunState.RUNNING, RunState.VERIFYING)


@dataclass(frozen=True)
class StepOutcome:
    """When to run the next unit: ``None`` ends the chain."""

    countdown: float | None
    phase: str | None = None


def run_one_step(run_uuid: str, *, clock: Callable[[], float] = time.monotonic) -> StepOutcome:
    """Run one unit of the run named ``run_uuid`` and return the next unit's countdown."""
    with _db.session_scope() as db:
        run = repo.get_run(db, run_uuid)
    if run is None or run.state not in ACTIVE_STATES:
        return StepOutcome(None, run.phase if run else None)
    started = clock()
    result = PHASES[Phase(run.phase)](run)
    busy = clock() - started
    if result.next == Next.STOP:
        return StepOutcome(None, run.phase)
    if result.next == Next.WAIT:
        return StepOutcome(result.countdown, run.phase)
    return StepOutcome(pace_seconds(busy, run.throttle_pct), run.phase)
