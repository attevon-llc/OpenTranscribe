"""Accuracy of a run: the paper pipeline's own score files, read (and, on request, written).

One scoring path: the numbers are ``ot-parity-score/v1`` files named
``scores_<system>_<set>_<dataset>_<kind>.json``, which is what ``scripts/bench/paper_bench`` writes
(``plan.score_steps``) and what ``paper_bench.collect`` pools into ``numbers.tex``. This module never
computes a metric: ``write_scores`` calls the two scorer CLIs with the options the paper
pre-registered (repo normaliser for WER, Whisper normaliser for ``wer_whisper``, DER at collars 0.25
and 0 against the word-derived reference turns, JER, segment-RTTM DER as a descriptive extra), and
``read_scores`` reads the files back. Pooling is ``paper_bench.stats.pooled_ratio``, the ratio of
sums the paper uses.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import score_asr_parity
import score_diar_parity
from paper_bench import stats
from paper_bench.collect import dataset_of
from paper_bench.plan import TCPWER_COLLAR_S

from parity.schema import Hypothesis, load_references

#: report key -> (score kind, metric name inside the score file).
SCORE_KEYS: dict[str, tuple[str, str]] = {
    'wer': ('asr', 'wer'),
    'wer_whisper': ('asr', 'wer_whisper'),
    'cpwer': ('asr', 'cpwer'),
    'der_025': ('diar_words', 'der_collar_0.25'),
    'der_0': ('diar_words', 'der_collar_0'),
    'jer': ('diar_words', 'jer'),
    'der_025_seg': ('diar_rttm', 'der_collar_0.25'),
    'der_0_seg': ('diar_rttm', 'der_collar_0'),
}
SPEAKER_KEYS = ('cpwer',)
TURN_KEYS = ('der_025', 'der_0', 'jer', 'der_025_seg', 'der_0_seg')
NO_SPEAKERS = 'the hypothesis carries no speaker labels'
NO_TURNS = 'the hypothesis carries no speaker turns'
SET_NAME = 'run'


@dataclass(slots=True)
class ScoreSet:
    """What the score files of one run say, per recording."""

    values: dict[str, dict[str, tuple[float, float]]] = field(
        default_factory=dict
    )  # rid -> key -> (value, n)
    dataset: dict[str, str] = field(default_factory=dict)  # rid -> dataset
    kinds_found: set[str] = field(default_factory=set)
    options: dict[str, Any] = field(default_factory=dict)  # kind -> scorer options of the file


def file_label(label: str) -> str:
    """The system field of a score file name: the paper's parser splits on the first underscore."""
    return label.replace('_', '-')


def read_scores(scores_dir: Path, label: str) -> ScoreSet:
    """Every ``scores_<label>_*.json`` in ``scores_dir``."""
    out = ScoreSet()
    for path in sorted(scores_dir.glob(f'scores_{file_label(label)}_*.json')):
        _system, _set, dataset, kind = dataset_of(path)
        doc = json.loads(path.read_text(encoding='utf-8'))
        out.kinds_found.add(kind)
        out.options[kind] = doc.get('options') or {}
        for rid, metrics in doc['recordings'].items():
            out.dataset.setdefault(rid, dataset)
            for key, (k, name) in SCORE_KEYS.items():
                cell = metrics.get(name) if k == kind else None
                if cell is not None and cell.get('value') is not None and cell.get('n'):
                    out.values.setdefault(rid, {})[key] = (cell['value'], float(cell['n']))
    return out


def pooled(values: list[tuple[float, float]]) -> float | None:
    """Ratio of sums over (rate, denominator) cells, as ``paper_bench.collect`` pools them."""
    return cast(
        float | None, stats.pooled_ratio([v * n for v, n in values], [n for _v, n in values])
    )


def _call(main: Any, argv: list[str]) -> str | None:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = main(argv)
    return None if code == 0 else (err.getvalue().strip() or f'exit code {code}')


def write_scores(
    run_dir: Path, ref_dir: Path, scores_dir: Path, label: str, rttm_root: Path | None
) -> dict[str, str]:
    """Run the scorer CLIs per reference corpus; returns ``"<kind>/<dataset>" -> error`` for failures."""
    src_dir = run_dir / 'hyp'
    hyp_ids = sorted(p.stem for p in src_dir.glob('*.json')) if src_dir.is_dir() else []
    scores_dir.mkdir(parents=True, exist_ok=True)
    hyp_dir = scores_dir / f'.staged-hyp-{file_label(label)}'
    _stage_hypotheses(src_dir, hyp_dir)
    try:
        return _score_staged(hyp_dir, hyp_ids, ref_dir, scores_dir, label, rttm_root)
    finally:
        shutil.rmtree(hyp_dir, ignore_errors=True)


def _stage_hypotheses(src_dir: Path, dest: Path) -> None:
    """Copy the hypotheses, giving words with no speaker one placeholder label.

    The cpWER scorer refuses a hypothesis with no speaker at all. WER ignores speakers, and the
    report drops the cpWER of such a hypothesis (``suppress_unlabelled_speakers``), so the label
    changes no reported number.
    """
    dest.mkdir(parents=True, exist_ok=True)
    for path in sorted(src_dir.glob('*.json')) if src_dir.is_dir() else []:
        doc = json.loads(path.read_text(encoding='utf-8'))
        for word in doc.get('words', []):
            if word.get('speaker') is None:
                word['speaker'] = 'unlabelled'
        (dest / path.name).write_text(json.dumps(doc), encoding='utf-8')


def _score_staged(
    hyp_dir: Path,
    hyp_ids: list[str],
    ref_dir: Path,
    scores_dir: Path,
    label: str,
    rttm_root: Path | None,
) -> dict[str, str]:
    refs = load_references(ref_dir, set(hyp_ids))
    by_corpus: dict[str, list[str]] = {}
    for rid in hyp_ids:
        if rid in refs:
            by_corpus.setdefault(refs[rid].corpus, []).append(rid)
    errors: dict[str, str] = {}
    root = ['--rttm-root', str(rttm_root)] if rttm_root else []
    for corpus, ids in sorted(by_corpus.items()):
        common = ['--hyp', str(hyp_dir), '--ref', str(ref_dir), '--recordings', ','.join(ids)]

        def out(kind: str, corpus: str = corpus) -> list[str]:
            name = f'scores_{file_label(label)}_{SET_NAME}_{corpus}_{kind}.json'
            return ['--out', str(scores_dir / name)]

        runs = (
            (
                'asr',
                score_asr_parity.main,
                ['--normalizer', 'whisper', '--tcpwer-collar', str(TCPWER_COLLAR_S)],
            ),
            ('diar_words', score_diar_parity.main, [*root, '--ref-turns', 'words']),
            ('diar_rttm', score_diar_parity.main, root),
        )
        for kind, main, extra in runs:
            failure = _call(main, [*common, *extra, *out(kind)])
            if failure:
                errors[f'{kind}/{corpus}'] = failure
    return errors


def suppress_unlabelled_speakers(
    scores: ScoreSet, hyps: dict[str, Hypothesis]
) -> dict[str, dict[str, str]]:
    """Drop speaker/turn metrics of hypotheses that carry none; returns rid -> key -> reason.

    A hypothesis without speaker labels still gets a cpWER number from the scorer (all its words
    land in one speaker), and one without turns gets a DER of pure missed speech; neither is a
    measurement of the engine, so they are removed from the report and said so.
    """
    reasons: dict[str, dict[str, str]] = {}
    for rid, cells in scores.values.items():
        hyp = hyps.get(rid)
        if hyp is None:
            continue
        drops = {}
        if not any(w.speaker is not None for w in hyp.words):
            drops.update(dict.fromkeys(SPEAKER_KEYS, NO_SPEAKERS))
        if not hyp.turns:
            drops.update(dict.fromkeys(TURN_KEYS, NO_TURNS))
        for key, why in drops.items():
            cells.pop(key, None)
            reasons.setdefault(rid, {})[key] = why
    return reasons
