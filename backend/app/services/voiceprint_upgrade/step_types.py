"""Plain types every phase shares: what a step decided, and the thresholds it applies."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.orm import Session

from app.core.constants.voiceprint_upgrade import VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD
from app.core.constants.voiceprint_upgrade import VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD_KEY
from app.core.constants.voiceprint_upgrade import VOICEPRINT_UPGRADE_QUALITY_FLOOR
from app.core.constants.voiceprint_upgrade import VOICEPRINT_UPGRADE_QUALITY_FLOOR_KEY
from app.services.system.system_settings_service import get_settings_map


class Next(StrEnum):
    """What the continuation does after a step."""

    #: Re-enqueue after the duty-cycle pause (§1.2 throttle).
    PACE = "pace"
    #: Re-enqueue after ``StepResult.countdown`` seconds, not paced (engine busy, backoff).
    WAIT = "wait"
    #: Do not re-enqueue: the run is paused, stopped, complete, or another chain owns it.
    STOP = "stop"


@dataclass(frozen=True)
class StepResult:
    """A step's decision. ``countdown`` is read only for ``Next.WAIT``."""

    next: Next
    countdown: float = 0.0

    @classmethod
    def pace(cls) -> StepResult:
        """Carry on with the next step, paced."""
        return cls(Next.PACE)

    @classmethod
    def wait(cls, seconds: float) -> StepResult:
        """Run again after ``seconds`` (never negative)."""
        return cls(Next.WAIT, max(0.0, float(seconds)))

    @classmethod
    def stop(cls) -> StepResult:
        """Stop the run."""
        return cls(Next.STOP)


@dataclass(frozen=True)
class Thresholds:
    """The two §1.7 settings, RAW cosine."""

    quality_floor: float
    outlier_threshold: float


def _float(raw: str | None, default: float) -> float:
    try:
        return float(raw) if raw is not None else default
    except ValueError:
        return default


def read_thresholds(db: Session) -> Thresholds:
    """The DB-backed settings with their coded defaults, in one query."""
    values = get_settings_map(
        db, [VOICEPRINT_UPGRADE_QUALITY_FLOOR_KEY, VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD_KEY]
    )
    return Thresholds(
        quality_floor=_float(
            values.get(VOICEPRINT_UPGRADE_QUALITY_FLOOR_KEY), VOICEPRINT_UPGRADE_QUALITY_FLOOR
        ),
        outlier_threshold=_float(
            values.get(VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD_KEY),
            VOICEPRINT_UPGRADE_OUTLIER_THRESHOLD,
        ),
    )


def pace_seconds(busy_s: float, throttle_pct: int) -> float:
    """The duty-cycle pause: ``busy × (100 − pct) / pct`` (§1.2); 100% never pauses."""
    pct = min(100, max(1, int(throttle_pct)))
    return max(0.0, busy_s) * (100 - pct) / pct
