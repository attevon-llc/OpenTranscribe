"""Diarization Error Rate with optimal speaker mapping, plus merge/split/stability analysis.

DER follows the NIST RT-09 / ``md-eval`` definition: within every span of constant reference
and hypothesis speaker sets, the error is ``max(N_ref, N_hyp) - N_correct`` speaker-seconds
(split into missed speech, false alarm and speaker confusion), divided by the total reference
speaker-seconds. Overlapped speech is scored. ``N_correct`` uses the one-to-one reference to
hypothesis mapping that maximises the matched speech time (Hungarian assignment; Bredin,
"pyannote.metrics", Interspeech 2017, section 3.1; NIST "The 2009 (RT-09) Rich Transcription
Meeting Recognition Evaluation Plan"). An optional ``collar`` excludes +-collar seconds around
every reference turn boundary, as ``md-eval`` does.

The repository's existing :func:`app.utils.diarization_metrics.der` wraps pyannote.metrics,
which is no longer installed; this module needs only numpy and scipy.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

Turn = tuple[float, float, str]
_ROUND = 6


@dataclass
class DerResult:
    """DER components in seconds, the speaker mapping and the overlap table."""

    ref_speech_s: float
    missed_s: float
    false_alarm_s: float
    confusion_s: float
    mapping: dict[str, str]
    ref_labels: list[str]
    hyp_labels: list[str]
    overlap_s: np.ndarray = field(repr=False)
    scored_ref_s: np.ndarray = field(repr=False)
    scored_hyp_s: np.ndarray = field(repr=False)

    @property
    def der(self) -> float:
        """Total error divided by reference speaker-seconds (0 when there is no reference)."""
        if self.ref_speech_s <= 0:
            return 0.0
        return (self.missed_s + self.false_alarm_s + self.confusion_s) / self.ref_speech_s


def _presence(turns: list[Turn], labels: list[str], pts: np.ndarray) -> np.ndarray:
    pres = np.zeros((len(pts) - 1, len(labels)), dtype=bool)
    index = {lab: i for i, lab in enumerate(labels)}
    for s, e, spk in turns:
        i0 = int(np.searchsorted(pts, round(s, _ROUND)))
        i1 = int(np.searchsorted(pts, round(e, _ROUND)))
        pres[i0:i1, index[spk]] = True
    return pres


def span_table(
    ref: list[Turn], hyp: list[Turn], collar: float = 0.0
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[str], list[str]]:
    """Cut the timeline at every turn boundary.

    Returns:
        ``(durations, scored_mask, ref_presence, hyp_presence, ref_labels, hyp_labels)`` where
        the presence matrices are ``(n_spans, n_speakers)`` booleans.
    """
    ref = [t for t in ref if t[1] > t[0]]
    hyp = [t for t in hyp if t[1] > t[0]]
    ref_labels = sorted({t[2] for t in ref})
    hyp_labels = sorted({t[2] for t in hyp})
    ref_bounds = sorted({round(x, _ROUND) for s, e, _ in ref for x in (s, e)})
    cuts = set(ref_bounds) | {round(x, _ROUND) for s, e, _ in hyp for x in (s, e)}
    if collar > 0:
        cuts |= {round(b + d, _ROUND) for b in ref_bounds for d in (-collar, collar)}
    pts = np.array(sorted(cuts), dtype=np.float64)
    if len(pts) < 2:
        empty = np.zeros((0, 0), dtype=bool)
        return np.zeros(0), np.zeros(0, dtype=bool), empty, empty, ref_labels, hyp_labels
    dur = np.diff(pts)
    scored = np.ones(len(dur), dtype=bool)
    if collar > 0 and ref_bounds:
        mid = (pts[:-1] + pts[1:]) / 2
        rb = np.array(ref_bounds)
        pos = np.clip(np.searchsorted(rb, mid), 1, max(len(rb) - 1, 1))
        near = np.minimum(np.abs(mid - rb[pos - 1]), np.abs(mid - rb[np.minimum(pos, len(rb) - 1)]))
        scored = near > collar - 1e-9
    return (
        dur,
        scored,
        _presence(ref, ref_labels, pts),
        _presence(hyp, hyp_labels, pts),
        ref_labels,
        hyp_labels,
    )


def compute_der(ref: list[Turn], hyp: list[Turn], collar: float = 0.0) -> DerResult:
    """Score ``hyp`` against ``ref`` (lists of ``(start, end, speaker)``)."""
    dur, scored, rp, hp, ref_labels, hyp_labels = span_table(ref, hyp, collar)
    w = dur * scored
    overlap = (rp * w[:, None]).T.astype(np.float64) @ hp.astype(np.float64)
    mapping: dict[str, str] = {}
    if overlap.size:
        rows, cols = linear_sum_assignment(-overlap)
        mapping = {
            ref_labels[i]: hyp_labels[j]
            for i, j in zip(rows, cols, strict=True)
            if overlap[i, j] > 0
        }
    n_ref, n_hyp = rp.sum(axis=1), hp.sum(axis=1)
    correct = np.zeros(len(dur))
    for r, h in mapping.items():
        correct += rp[:, ref_labels.index(r)] & hp[:, hyp_labels.index(h)]
    missed = float((np.maximum(0, n_ref - n_hyp) * w).sum())
    false_alarm = float((np.maximum(0, n_hyp - n_ref) * w).sum())
    confusion = float(((np.minimum(n_ref, n_hyp) - correct) * w).sum())
    return DerResult(
        ref_speech_s=float((n_ref * w).sum()),
        missed_s=missed,
        false_alarm_s=false_alarm,
        confusion_s=confusion,
        mapping=mapping,
        ref_labels=ref_labels,
        hyp_labels=hyp_labels,
        overlap_s=overlap,
        scored_ref_s=(rp * w[:, None]).sum(axis=0),
        scored_hyp_s=(hp * w[:, None]).sum(axis=0),
    )


def merged_and_split(
    res: DerResult, min_overlap_s: float = 1.0, min_fraction: float = 0.2
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Hypothesis speakers covering several references (merged) and the reverse (split).

    A reference speaker counts toward a hypothesis speaker when they share at least
    ``min_overlap_s`` seconds and at least ``min_fraction`` of the hypothesis speaker's speech
    (merge test) or of the reference speaker's speech (split test).
    """
    merged: list[dict[str, object]] = []
    split: list[dict[str, object]] = []
    for j, h in enumerate(res.hyp_labels):
        total = res.scored_hyp_s[j]
        refs = [
            res.ref_labels[i]
            for i in range(len(res.ref_labels))
            if res.overlap_s[i, j] >= min_overlap_s and res.overlap_s[i, j] >= min_fraction * total
        ]
        if len(refs) > 1:
            merged.append({'hyp': h, 'refs': refs})
    for i, r in enumerate(res.ref_labels):
        total = res.scored_ref_s[i]
        hyps = [
            res.hyp_labels[j]
            for j in range(len(res.hyp_labels))
            if res.overlap_s[i, j] >= min_overlap_s and res.overlap_s[i, j] >= min_fraction * total
        ]
        if len(hyps) > 1:
            split.append({'ref': r, 'hyps': hyps})
    return merged, split


def label_stability(ref: list[Turn], hyp: list[Turn]) -> dict[str, list[str | None]]:
    """Per reference speaker, the dominant hypothesis label of each of its turns, in time order.

    A turn's dominant label is the hypothesis speaker covering more than half of it (else
    ``None``). A change between consecutive non-``None`` entries is a relabel.
    """
    hyp_labels = sorted({t[2] for t in hyp if t[1] > t[0]})
    out: dict[str, list[str | None]] = {}
    for s, e, spk in sorted(ref):
        if e <= s:
            continue
        cover = dict.fromkeys(hyp_labels, 0.0)
        for hs, he, hl in hyp:
            cover[hl] += max(0.0, min(e, he) - max(s, hs))
        best = max(hyp_labels, key=lambda lab: cover[lab], default=None)
        dominant = best if best is not None and cover[best] > 0.5 * (e - s) else None
        out.setdefault(spk, []).append(dominant)
    return out


def count_relabels(seq: list[str | None]) -> int:
    """Number of label changes in a sequence, ignoring ``None`` gaps."""
    labels = [x for x in seq if x is not None]
    return sum(a != b for a, b in zip(labels, labels[1:], strict=False))
