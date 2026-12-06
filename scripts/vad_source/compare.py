"""An arm's decode run against the A0 run of the same leg: the deltas the sx2.* gate rows bound.

Both runs are ``run-baseline3.sh`` directories (``scores.<side>.json``, ``<side>/<system>/*.json``,
``fw/windows/<recording>/windows.json``). From them this module reads the scorer's numbers (WER,
insertion rate, cpWER, WSER, word timing) and computes the two that need the windows and the
reference words: V-3 (hypothesis words more than 1 s from any reference word) and V-4 (reference
words outside every window). It writes one ``ot-parity-score/v1`` document whose aggregate is the
arm minus A0, so ``parity_gate.py --family whisper --key-prefix sx2.`` reads it unchanged.

"Worst file" is the largest per-file difference; "pooled" is the difference of the pooled rates.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parity import report
from parity.normalize import Token, tokenize
from parity.region import crop_tokens, effective_region
from parity.schema import Hypothesis, Reference, load_hypotheses, load_reference

from vad_source import metrics

SYSTEM = 'sx2-compare'
TIMING_KEY = 'word_start_median_abs_s'
KEYS = ('wer', 'insertion_rate', 'cpwer', 'wser', 'pct_start_within_100ms', TIMING_KEY)
SR = 16000


@dataclass(frozen=True, slots=True)
class FileNumbers:
    """What one recording of one run measures."""

    scores: dict[str, float]
    ref_words: int
    missed_words: int
    hallucinated_words: int
    region: tuple[float, float]


@dataclass(frozen=True, slots=True)
class Run:
    """A run directory read: the scorer's pooled numbers and every recording's."""

    pooled: dict[str, float]
    files: dict[str, FileNumbers]


def _system_dir(side_dir: Path) -> Path:
    found = [d for d in side_dir.iterdir() if d.is_dir() and d.name != 'windows']
    if len(found) != 1:
        raise SystemExit(f'{side_dir}: expected one hypothesis directory, found {len(found)}')
    return found[0]


def _reference(refs: Path, recording: str) -> Reference:
    found = sorted(refs.glob(f'*/{recording}.json'))
    if len(found) != 1:
        raise SystemExit(f'{refs}: expected one reference for {recording}, found {len(found)}')
    return load_reference(found[0])


def _window_intervals(run: Path, recording: str) -> list[metrics.Interval]:
    doc = json.loads((run / 'fw' / 'windows' / recording / 'windows.json').read_text())
    return [(a / SR, b / SR) for w in doc['windows'] for a, b in w['ranges']]


def _midpoints(tokens: list[Token]) -> list[float]:
    return [(t.start + t.end) / 2.0 for t in tokens if t.start is not None and t.end is not None]


def _file(
    run: Path, recording: str, scores: dict[str, Any], ref: Reference, hyp: Hypothesis
) -> FileNumbers:
    region = effective_region(ref.scored_region, hyp.duration_s)
    ref_tokens = crop_tokens(tokenize((w.w, w.start, w.end, w.speaker) for w in ref.words), region)
    hyp_tokens = crop_tokens(tokenize((w.w, w.start, w.end, w.speaker) for w in hyp.words), region)
    ref_words = [(t.start, t.end) for t in ref_tokens if t.start is not None and t.end is not None]
    return FileNumbers(
        scores={k: float(scores['recordings'][recording][k]['value']) for k in KEYS},
        ref_words=len(ref_words),
        missed_words=metrics.missed_words(
            _midpoints(ref_tokens), _window_intervals(run, recording)
        ),
        hallucinated_words=metrics.words_far_from(_midpoints(hyp_tokens), ref_words),
        region=region,
    )


def read_run(run: Path, side: str, refs: Path) -> Run:
    """Every recording of a run directory, and the scorer's pooled numbers."""
    scores = json.loads((run / f'scores.{side}.json').read_text())
    hyps = load_hypotheses(_system_dir(run / side))
    files = {
        rid: _file(run, rid, scores, _reference(refs, rid), hyp)
        for rid, hyp in sorted(hyps.items())
    }
    return Run({k: float(scores['aggregate'][k]['value']) for k in KEYS}, files)


def compare(arm: Run, base: Run, name: str, base_name: str) -> dict[str, Any]:
    """The ``ot-parity-score/v1`` document of ``arm`` minus ``base`` over their common files."""
    if arm.files.keys() != base.files.keys():
        raise SystemExit(f'recordings differ: {sorted(arm.files)} against {sorted(base.files)}')
    n = len(arm.files)
    words = sum(f.ref_words for f in arm.files.values())

    def worst(get: Callable[[FileNumbers], float]) -> float:
        return max(get(arm.files[r]) - get(base.files[r]) for r in arm.files)

    def rate(run: Run, count: Callable[[FileNumbers], int]) -> float:
        return sum(count(f) for f in run.files.values()) / sum(
            f.ref_words for f in run.files.values()
        )

    def pooled(key: str) -> float:
        return arm.pooled[key] - base.pooled[key]

    aggregate = {
        'wer_worst_file_minus_a0': report.metric(worst(lambda f: f.scores['wer']), n),
        'wer_pooled_minus_a0': report.metric(pooled('wer'), words),
        'insertion_rate_worst_file_minus_a0': report.metric(
            worst(lambda f: f.scores['insertion_rate']), n
        ),
        'hallucination_rate_worst_file_minus_a0': report.metric(
            worst(lambda f: f.hallucinated_words / f.ref_words), n
        ),
        'missed_speech_pooled_minus_a0': report.metric(
            rate(arm, lambda f: f.missed_words) - rate(base, lambda f: f.missed_words), words
        ),
        'start_within_100ms_pooled_minus_a0': report.metric(
            pooled('pct_start_within_100ms'), words
        ),
        'start_median_abs_s_pooled_minus_a0': report.metric(pooled(TIMING_KEY), words),
        'cpwer_pooled_minus_a0': report.metric(pooled('cpwer'), words),
        'wser_pooled_minus_a0': report.metric(pooled('wser'), words),
    }
    recordings = {
        rid: {
            f'{who}.{key}': report.metric(value, run.files[rid].ref_words)
            for who, run in (('arm', arm), ('a0', base))
            for key, value in {
                **run.files[rid].scores,
                'missed_speech': run.files[rid].missed_words / run.files[rid].ref_words,
                'hallucination_rate': run.files[rid].hallucinated_words / run.files[rid].ref_words,
            }.items()
        }
        for rid in sorted(arm.files)
    }
    return report.score_document(
        'asr',
        f'{SYSTEM}:{name}-vs-{base_name}',
        aggregate=aggregate,
        recordings=recordings,
        regions={rid: arm.files[rid].region for rid in sorted(arm.files)},
    )
