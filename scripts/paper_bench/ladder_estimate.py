"""How long a ladder leg takes, from its audio hours and the speed recorded so far.

A leg's run time is its audio divided by the ASR speed (RTFx) plus its audio divided by the
diarization speed, counted one after the other (a safe upper bound: the engine overlaps them), plus
a fixed overhead for the stack start, the engine restart, the export and the scoring. The ASR speed
comes from, in order: a finished leg of the ladder, a table the operator passes (``leg id``,
``catalog id:precision`` or ``catalog id`` to RTFx), a cited anchor, and last an assumption. Every
estimate says which of the four it used, so a total is never read as more certain than it is.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from paper_bench.ladder_systems import LadderLeg

#: Large V3 Turbo through the engine on the RTX 3080 Ti, AMI dev, diarization off: FP16 224.3x,
#: INT8 251.5x and 253.5x (``docs-site/docs/features/model-precision.md``, run M-2A, 2026-12-08).
ANCHORS: dict[str, float] = {'large-v3-turbo:fp16': 224.3, 'large-v3-turbo:int8': 252.5}
#: Speakrs diarization on the same card, 475x and 498x real time
#: (``engine/config/profiles/rtx3080ti-12g.toml``, row S1).
DIAR_RTFX = 475.0
#: ASR speed of a model nothing has measured: deliberately slow, so the total errs long.
ASSUMED_ASR_RTFX = 100.0
#: Stack start (up to 30 min allowed, minutes in practice), engine restart, export and scoring.
LEG_OVERHEAD_S = 900.0


@dataclass(frozen=True, slots=True)
class LegEstimate:
    """Estimated seconds of one leg and where its speed came from."""

    leg_id: str
    audio_s: float
    asr_rtfx: float
    source: str
    run_s: float
    total_s: float


@dataclass(frozen=True, slots=True)
class LadderEstimate:
    """The estimate of the runnable legs, and the ids of the legs that cannot run yet."""

    legs: list[LegEstimate]
    blocked: list[str] = field(default_factory=list)

    @property
    def total_s(self) -> float:
        """Estimated seconds of every runnable leg run one after the other."""
        return sum(e.total_s for e in self.legs)


def _speed(
    leg: LadderLeg, recorded: Mapping[str, float], table: Mapping[str, float]
) -> tuple[float, str]:
    if leg.id in recorded:
        return recorded[leg.id], 'recorded'
    catalog = leg.model.catalog_id
    for key in (leg.id, f'{catalog}:{leg.precision}', catalog):
        if key in table:
            return table[key], 'table'
    anchor = ANCHORS.get(f'{catalog}:{leg.precision}')
    if anchor is not None:
        return anchor, 'anchor'
    return ASSUMED_ASR_RTFX, 'assumed'


def estimate_leg(
    leg: LadderLeg,
    audio_s: float,
    recorded: Mapping[str, float],
    table: Mapping[str, float],
) -> LegEstimate:
    """Seconds one leg needs for ``audio_s`` seconds of audio."""
    rtfx, source = _speed(leg, recorded, table)
    run_s = audio_s / rtfx + audio_s / DIAR_RTFX
    return LegEstimate(leg.id, audio_s, rtfx, source, run_s, run_s + LEG_OVERHEAD_S)


def estimate_ladder(
    legs: Sequence[LadderLeg],
    audio_s: float,
    recorded: Mapping[str, float],
    table: Mapping[str, float],
) -> LadderEstimate:
    """The estimate of every runnable leg; blocked legs are named, not counted."""
    return LadderEstimate(
        [estimate_leg(leg, audio_s, recorded, table) for leg in legs if leg.blocked is None],
        [leg.id for leg in legs if leg.blocked],
    )
