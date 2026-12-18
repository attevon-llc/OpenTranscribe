"""Reading the ladder: card-size classes, the Pareto front, and the best model for each card.

Pure functions over ``Row`` values, so the choices the report prints are unit-tested. A row is one
finished leg: pooled WER, DER and JER over the AMI and ICSI recordings (a fraction, 0.10 is 10 %),
speed as RTFx (audio seconds per wall second of the whole engine job) and the highest peak of
GPU memory the engine process held while it ran.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: Card sizes of the "fits on" view, GB; a model above the last is in the open class below.
CARD_GB = (4, 6, 8, 12)
TOP_CLASS = '24+'
CLASS_LABELS = (*(str(gb) for gb in CARD_GB), TOP_CLASS)
#: "Within one WER point": one percentage point of word error rate, as a fraction.
WER_TOLERANCE = 0.01
MIB_PER_GB = 1024


@dataclass(frozen=True, slots=True)
class Row:
    """The measurements of one finished leg; a value that was not measured is ``None``."""

    leg: str
    model: str
    family: str
    precision: str
    diar_mode: str
    wer: float | None
    der: float | None
    jer: float | None
    rtfx: float | None
    peak_vram_mib: int | None
    n_recordings: int
    audio_h: float


@dataclass(frozen=True, slots=True)
class Metric:
    """An error metric of a row, drawn against speed."""

    key: str
    label: str
    get: Callable[[Row], float | None]


WER = Metric('wer', 'WER', lambda r: r.wer)
DER = Metric('der', 'DER (collar 0.25, word turns)', lambda r: r.der)


def vram_class(peak_mib: int | None) -> str | None:
    """The smallest card class (GB, or ``24+``) whose memory holds ``peak_mib``; ``None`` unmeasured."""
    if peak_mib is None:
        return None
    for gb in CARD_GB:
        if peak_mib <= gb * MIB_PER_GB:
            return str(gb)
    return TOP_CLASS


@dataclass(frozen=True, slots=True)
class Grouped:
    """Rows by the smallest class that holds them, and the rows with no measured peak."""

    classes: dict[str, list[Row]]
    unmeasured: list[Row]


def group_by_class(rows: Sequence[Row]) -> Grouped:
    """Each row in exactly one class; the classes are always all present, in size order."""
    classes: dict[str, list[Row]] = {label: [] for label in CLASS_LABELS}
    unmeasured: list[Row] = []
    for row in rows:
        label = vram_class(row.peak_vram_mib)
        (unmeasured if label is None else classes[label]).append(row)
    return Grouped(classes, unmeasured)


def pareto_front(rows: Sequence[Row], metric: Metric) -> list[Row]:
    """Rows no other row beats on speed and error at once, from slowest to fastest.

    A row with no speed or no value of the metric is left out. Equal points all stay.
    """
    points = [
        (r, r.rtfx, err) for r in rows if r.rtfx is not None and (err := metric.get(r)) is not None
    ]

    def dominated(speed: float, err: float) -> bool:
        return any(s >= speed and e <= err and (s > speed or e < err) for _, s, e in points)

    kept = [r for r, speed, err in points if not dominated(speed, err)]
    return sorted(kept, key=lambda r: (r.rtfx or 0.0, r.leg))


@dataclass(frozen=True, slots=True)
class ClassBest:
    """What a card of ``card`` GB can run: the most accurate model, and the fastest near it."""

    card: str
    candidates: int
    most_accurate: Row | None
    fastest_near_best: Row | None


def _by_accuracy(row: Row) -> tuple[float, float, str]:
    return (row.wer if row.wer is not None else float('inf'), -(row.rtfx or 0.0), row.leg)


def best_per_class(rows: Sequence[Row], tolerance: float = WER_TOLERANCE) -> list[ClassBest]:
    """For every card size, the best of every model whose measured peak fits it.

    A card of N GB runs anything that fits N GB, so the 8 GB answer may be a model of the 4 GB
    class. The most accurate is the lowest WER (a tie goes to the faster); the fastest near it is
    the highest RTFx among models within ``tolerance`` of that WER, the best itself included.
    """
    out: list[ClassBest] = []
    for label in CLASS_LABELS:
        limit = None if label == TOP_CLASS else int(label) * MIB_PER_GB
        fits = [
            r
            for r in rows
            if r.peak_vram_mib is not None and (limit is None or r.peak_vram_mib <= limit)
        ]
        scored = [r for r in fits if r.wer is not None]
        if not scored:
            out.append(ClassBest(label, len(fits), None, None))
            continue
        best = min(scored, key=_by_accuracy)
        ceiling = (best.wer or 0.0) + tolerance + 1e-12
        near = [r for r in scored if r.rtfx is not None and (r.wer or 0.0) <= ceiling]
        fastest = max(near, key=lambda r: (r.rtfx or 0.0, -(r.wer or 0.0), r.leg), default=None)
        out.append(ClassBest(label, len(fits), best, fastest))
    return out


def rank_by_accuracy(rows: Sequence[Row]) -> list[Row]:
    """Lowest WER first, ties to the faster; rows with no WER last."""
    return sorted(rows, key=_by_accuracy)


def rank_by_speed(rows: Sequence[Row]) -> list[Row]:
    """Highest RTFx first, ties to the lower WER; rows with no speed last."""
    return sorted(
        rows,
        key=lambda r: (-(r.rtfx if r.rtfx is not None else float('-inf')), _by_accuracy(r)),
    )
