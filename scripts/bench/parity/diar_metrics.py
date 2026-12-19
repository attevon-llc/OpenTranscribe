"""Diarization parity metrics: DER at two collars and JER, cropped to the scored region.

Library (docs: https://pyannote.github.io/pyannote-metrics/ , ``pyannote-metrics==4.2.0``):
``DiarizationErrorRate(collar, skip_overlap)`` and ``JaccardErrorRate``, evaluated with a ``uem``
so both reference and hypothesis are cropped to the effective region (``region.py``). Nothing
is re-implemented: components come from ``metric(ref, hyp, uem=..., detailed=True)`` and
recordings are pooled by summing those components and handing them back to the metric's own
``compute_metric``, which is how pyannote itself aggregates over files.

⚠️ ``collar=0.25`` is pyannote's parameter, not NIST's: pyannote removes ``collar / 2`` on EACH side
of every reference boundary (0.125 s here), so it is a 0.25 s window in total. The names below
(``der_collar_0.25``) say "the pyannote 0.25 setting" so numbers stay comparable with
``scripts/diar-native-der-parity.py``'s ``DER(0.25)``. Overlap is always scored (``skip_overlap``
False).

Metrics (``report.py`` units: fractions in [0, 1]; ``n`` is reference speech seconds for DER and
reference speaker count for JER):
``der_collar_0.25``, ``der_collar_0`` with their ``_missed`` / ``_false_alarm`` / ``_confusion`` parts (each a
fraction of reference speech), and ``jer``.

Reference turns (``ref_turns``): ``rttm`` (default) scores against the reference RTTM, built from
NXT segment boundaries, so a pause inside a segment counts as reference speech. ``words`` builds the
reference from the reference word times instead, the construction of the BUT AMI-diarization-setup
``only_words`` RTTMs (https://github.com/BUTSpeechFIT/AMI-diarization-setup, README intro): all
words are speech, adjacent word segments of one speaker are merged, same-speaker segments
separated by silence are never merged, vocal sounds are excluded. The README gives no numeric gap,
so ``words_merge_gap_s`` (default 1 ms, float rounding only) is the one recorded choice. Published
AMI diarization numbers use this kind of reference; the segment RTTM does not give comparable ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from parity import report
from parity.region import effective_region
from parity.schema import Hypothesis, Reference, Turn

if TYPE_CHECKING:
    from pyannote.core import Annotation

REF_TURNS = ('rttm', 'words')
WORDS_MERGE_GAP_S = 0.001
DER_COLLARS = {'der_collar_0.25': 0.25, 'der_collar_0': 0.0}
_DER_PARTS = {
    'missed': 'missed detection',
    'false_alarm': 'false alarm',
    'confusion': 'confusion',
}


@dataclass(slots=True)
class DiarCounts:
    """Per-recording pyannote components for each metric, plus the scored region."""

    components: dict[str, dict[str, float]]
    region: tuple[float, float]


def _annotation(turns: list[Turn], uri: str) -> Annotation:
    from pyannote.core import Annotation, Segment

    ann = Annotation(uri=uri)
    for i, turn in enumerate(turns):
        if turn.end > turn.start:
            ann[Segment(turn.start, turn.end), i] = turn.speaker
    return ann


def words_annotation(
    ref: Reference, uri: str, merge_gap_s: float = WORDS_MERGE_GAP_S
) -> Annotation:
    """Reference turns from the reference words: one segment per run of touching same-speaker words."""
    from pyannote.core import Annotation, Segment

    timed = sorted(
        (
            (w.start, w.end, w.speaker)
            for w in ref.words
            if w.start is not None and w.end is not None and w.speaker
        ),
        key=lambda t: (t[0], t[1]),
    )
    if not timed:
        raise ValueError(f'{uri}: no timed, speaker-labelled reference words for --ref-turns words')
    runs: dict[str, list[list[float]]] = {}
    for start, end, speaker in timed:
        spans = runs.setdefault(speaker, [])
        if spans and start - spans[-1][1] <= merge_gap_s:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    ann = Annotation(uri=uri)
    for speaker, spans in runs.items():
        for i, (start, end) in enumerate(spans):
            if end > start:
                ann[Segment(start, end), f'{speaker}#{i}'] = speaker
    return ann


def resolve_rttm(turns_rttm: str, roots: list[Path]) -> Path:
    """Find the reference RTTM: an absolute path as given, else relative to the first root with it."""
    path = Path(turns_rttm)
    candidates = [path] if path.is_absolute() else [root / turns_rttm for root in roots]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f'reference RTTM {turns_rttm!r} not found under {[str(c) for c in candidates]}'
    )


def _metrics() -> dict[str, Any]:
    from pyannote.metrics.diarization import DiarizationErrorRate, JaccardErrorRate

    out: dict[str, Any] = {
        name: DiarizationErrorRate(collar=collar, skip_overlap=False)
        for name, collar in DER_COLLARS.items()
    }
    out['jer'] = JaccardErrorRate(collar=0.0, skip_overlap=False)
    return out


def count_recording(
    ref: Reference,
    hyp: Hypothesis,
    rttm_roots: list[Path],
    *,
    crop: bool = True,
    ref_turns: str = 'rttm',
) -> DiarCounts:
    """Score one recording. ``crop=False`` skips the region (only the crop-trap test uses it)."""
    from pyannote.core import Segment, Timeline
    from rttm_io import read_rttm

    if ref_turns not in REF_TURNS:
        raise ValueError(f'ref_turns must be one of {REF_TURNS}, got {ref_turns!r}')
    region = effective_region(ref.scored_region, hyp.duration_s)
    if ref_turns == 'words':
        reference = words_annotation(ref, ref.recording_id)
    else:
        reference = read_rttm(resolve_rttm(ref.turns_rttm, rttm_roots))
    hypothesis = _annotation(list(hyp.turns), hyp.recording_id)
    uem = Timeline([Segment(*region)]) if crop else None
    components = {
        name: dict(metric(reference, hypothesis, uem=uem, detailed=True))
        for name, metric in _metrics().items()
    }
    return DiarCounts(components, region)


def summarize(counts: list[DiarCounts]) -> dict[str, dict[str, float | int | None]]:
    """Pool components over ``counts`` and report every diarization metric."""
    metrics = _metrics()
    out: dict[str, dict[str, float | int | None]] = {}
    for name, metric in metrics.items():
        keys = {k for c in counts for k in c.components[name]}
        pooled = {k: sum(c.components[name].get(k, 0.0) for c in counts) for k in keys}
        if name == 'jer':
            n = pooled.get('speaker count', 0.0)
            out[name] = report.metric(metric.compute_metric(pooled) if n else None, n)
            continue
        total = pooled.get('total', 0.0)
        out[name] = report.metric(metric.compute_metric(pooled) if total else None, total)
        for part, key in _DER_PARTS.items():
            out[f'{name}_{part}'] = report.metric(pooled[key] / total if total else None, total)
    return out
