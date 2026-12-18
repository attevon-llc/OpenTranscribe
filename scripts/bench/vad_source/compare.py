"""An arm's decode run against the A0 run of the same leg: the deltas the sx2.* gate rows bound.

Both runs are ``run-baseline3.sh`` directories (``scores.<side>.json``, ``<side>/<system>/*.json``,
``fw/windows/<recording>/windows.json``). From them this module reads the scorer's numbers (WER,
insertion rate, cpWER, WSER, word timing) and computes the two that need the windows and the
reference words: V-3 (hypothesis words more than 1 s from any reference word) and V-4 (reference
words outside every window). It writes one ``ot-parity-score/v1`` document whose aggregate is the
arm minus A0, so ``parity_gate.py --family whisper --key-prefix sx2.`` reads it unchanged.

"Worst file" is the largest per-file difference; "pooled" is the difference of the pooled rates.

V-6 (cpWER, WSER) needs speaker labels on the decoded words, and a decode leg's words carry none.
So the speakers are assigned here, the same way for both runs: the app's own ``assign_speakers``
over one set of diarization turns (``--turns-from``, the v0.7.0 app's hypotheses). The difference
between the runs is then the VAD change alone. Without turns the two rows are not computed: they are
left out of the aggregate and named under ``not_measured``, so the gate refuses the file instead of
passing a delta of two unlabelled 1.0 scores.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from parity import asr_metrics, report
from parity.normalize import Token, tokenize
from parity.region import crop_tokens, effective_region
from parity.schema import Hypothesis, Reference, load_hypotheses, load_reference
from vendor_sim import transcript
from vendor_sim.transcript import OurTurn

from vad_source import metrics

SYSTEM = 'sx2-compare'
TIMING_KEY = 'word_start_median_abs_s'
KEYS = ('wer', 'insertion_rate', 'pct_start_within_100ms', TIMING_KEY)
SPEAKER_KEYS = ('cpwer', 'wser')
Turns = Mapping[str, Sequence[OurTurn]]
SR = 16000
NO_TURNS_REASON = (
    'decoded words carry no speaker labels and no diarization turns were given '
    '(--turns-from), so cpWER and WSER of both runs would be 1.0 and their delta 0'
)


@dataclass(frozen=True, slots=True)
class FileNumbers:
    """What one recording of one run measures."""

    scores: dict[str, float]
    counts: asr_metrics.AsrCounts | None
    ref_words: int
    missed_words: int
    hallucinated_words: int
    region: tuple[float, float]


@dataclass(frozen=True, slots=True)
class Run:
    """A run directory read: the scorer's pooled numbers and every recording's."""

    pooled: dict[str, float]
    files: dict[str, FileNumbers]

    @property
    def speaker_measured(self) -> bool:
        """Whether cpWER and WSER were scored on speakers assigned from shared turns."""
        return all(k in self.pooled for k in SPEAKER_KEYS)


def load_turns(hyp_dir: Path) -> dict[str, tuple[OurTurn, ...]]:
    """The diarization turns of each recording in a directory of ``ot-parity-hyp/v1`` files."""
    turns = {
        rid: tuple(OurTurn(t.start, t.end, t.speaker) for t in hyp.turns)
        for rid, hyp in load_hypotheses(hyp_dir).items()
    }
    if not any(turns.values()):
        raise SystemExit(f'{hyp_dir}: no diarization turns in any hypothesis')
    return turns


def _with_speakers(hyp: Hypothesis, turns: Sequence[OurTurn]) -> Hypothesis:
    """``hyp`` with each word's speaker assigned by the app's ``assign_speakers`` over ``turns``."""
    if not turns:
        raise SystemExit(f'{hyp.recording_id}: no diarization turns to assign speakers from')
    words = [{'word': w.w, 'start': w.start, 'end': w.end} for w in hyp.words]
    speakers = transcript.assign_words(words, turns)
    return replace(
        hyp, words=tuple(replace(w, speaker=s) for w, s in zip(hyp.words, speakers, strict=True))
    )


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
    run: Path,
    recording: str,
    scores: dict[str, Any],
    ref: Reference,
    hyp: Hypothesis,
    turns: Turns | None,
) -> FileNumbers:
    region = effective_region(ref.scored_region, hyp.duration_s)
    ref_tokens = crop_tokens(tokenize((w.w, w.start, w.end, w.speaker) for w in ref.words), region)
    hyp_tokens = crop_tokens(tokenize((w.w, w.start, w.end, w.speaker) for w in hyp.words), region)
    ref_words = [(t.start, t.end) for t in ref_tokens if t.start is not None and t.end is not None]
    counts = None
    numbers = {k: float(scores['recordings'][recording][k]['value']) for k in KEYS}
    if turns is not None:
        counts = asr_metrics.count_recording(ref, _with_speakers(hyp, turns.get(recording, ())))
        numbers.update(_speaker_rates([counts]))
    return FileNumbers(
        scores=numbers,
        counts=counts,
        ref_words=len(ref_words),
        missed_words=metrics.missed_words(
            _midpoints(ref_tokens), _window_intervals(run, recording)
        ),
        hallucinated_words=metrics.words_far_from(_midpoints(hyp_tokens), ref_words),
        region=region,
    )


def _speaker_rates(counts: list[asr_metrics.AsrCounts]) -> dict[str, float]:
    pooled = asr_metrics.summarize(counts)
    return {k: float(pooled[k]['value'] or 0.0) for k in SPEAKER_KEYS}


def read_run(run: Path, side: str, refs: Path, turns: Turns | None = None) -> Run:
    """Every recording of a run directory, and the scorer's pooled numbers.

    With ``turns`` the speaker rows (cpWER, WSER) are scored on words assigned to those turns; the
    scorer's own cpWER and WSER, computed on unlabelled words, are never read.
    """
    scores = json.loads((run / f'scores.{side}.json').read_text())
    hyps = load_hypotheses(_system_dir(run / side))
    files = {
        rid: _file(run, rid, scores, _reference(refs, rid), hyp, turns)
        for rid, hyp in sorted(hyps.items())
    }
    pooled = {k: float(scores['aggregate'][k]['value']) for k in KEYS}
    if turns is not None:
        pooled.update(_speaker_rates([f.counts for f in files.values() if f.counts]))
    return Run(pooled, files)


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
    }
    measured = arm.speaker_measured and base.speaker_measured
    if measured:
        aggregate.update(
            {f'{k}_pooled_minus_a0': report.metric(pooled(k), words) for k in SPEAKER_KEYS}
        )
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
    doc = report.score_document(
        'asr',
        f'{SYSTEM}:{name}-vs-{base_name}',
        aggregate=aggregate,
        recordings=recordings,
        regions={rid: arm.files[rid].region for rid in sorted(arm.files)},
    )
    if not measured:
        doc['not_measured'] = {f'{k}_pooled_minus_a0': NO_TURNS_REASON for k in SPEAKER_KEYS}
    return cast(dict[str, Any], doc)
