"""Row E-5: the fallback after a flagged participant (plan section 5.6, "the fallback, kept simple").

A flagged recording gets one ordinary diarization job. Our turns inside the flagged participant's
region replace that participant; every other participant keeps the vendor's turns as given. The
error is read inside that region only (a multi-segment ``uem``, pyannote.metrics) at the pyannote
0.25 collar of ``parity/diar_metrics.py``, and compared with our full diarization on the same
region: ``der_delta`` is the hybrid's DER minus the full run's.
"""

from __future__ import annotations

from collections.abc import Sequence

from parity.diar_metrics import DER_COLLARS

from vendor_sim import spans as sp
from vendor_sim.model import Timeline
from vendor_sim.spans import Span

Turn = tuple[str, float, float]  # (speaker label, start, end)


def flagged_region(timeline: Timeline) -> tuple[list[str], list[Span]]:
    """``(flagged participant ids, the union of their talk time)``; flagged means several voices."""
    ids = [p.id for p in timeline.participants if len(p.members) > 1]
    region = sp.merge(s for p in timeline.participants if p.id in ids for s in p.turns)
    return ids, region


def hybrid_turns(timeline: Timeline, ours: Sequence[Turn]) -> list[Turn]:
    """The vendor's other participants, then our turns restricted to the flagged region."""
    ids, region = flagged_region(timeline)
    turns: list[Turn] = [
        (f'vendor:{p.id}', a, b)
        for p in timeline.participants
        if p.id not in ids
        for a, b in p.turns
    ]
    for label, a, b in ours:
        turns += [
            (f'ours:{label}', x, y) for x, y in sp.subtract([(a, b)], sp.subtract([(a, b)], region))
        ]
    return turns


def _annotation(turns: Sequence[Turn]) -> object:
    from pyannote.core import Annotation, Segment

    ann = Annotation()
    for i, (label, a, b) in enumerate(turns):
        if b > a:
            ann[Segment(a, b), i] = label
    return ann


def region_components(
    reference: object, hypothesis: Sequence[Turn], region: Sequence[Span]
) -> dict[str, float]:
    """Pyannote's DER components of ``hypothesis`` against ``reference`` inside ``region``."""
    from pyannote.core import Segment
    from pyannote.core import Timeline as PyTimeline
    from pyannote.metrics.diarization import DiarizationErrorRate

    metric = DiarizationErrorRate(collar=DER_COLLARS['der_collar_0.25'], skip_overlap=False)
    uem = PyTimeline([Segment(a, b) for a, b in region])
    parts = dict(metric(reference, _annotation(hypothesis), uem=uem, detailed=True))
    return {k: float(parts[k]) for k in ('total', 'confusion', 'missed detection', 'false alarm')}


def der(parts: dict[str, float]) -> float | None:
    """Return the diarization error rate from DER components, or ``None`` when the reference has no speech."""
    total = parts['total']
    return (
        (parts['confusion'] + parts['missed detection'] + parts['false alarm']) / total
        if total
        else None
    )
