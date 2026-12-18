#!/usr/bin/env python3
"""The comparison targets of the model parity harness: oracle, Rust tool, views and tolerances.

    python3 scripts/bench/model_parity/compare_targets.py --list      # TSV for run-model-parity.sh

One entry per thing a parity gate can name. The tolerances are the provisional ones of plan 3.1; a
first leg records the measured agreement, and a limit is only ever loosened with a written reason in
``docs/results/benchmark-corpus/parity_thresholds.json`` (the gate's single home), never here: the numbers
below decide what ``compare.py`` calls a failure, the thresholds file decides what the gate calls a
regression, and ``test_model_parity_harness.py`` holds the two equal.

The Rust side writes the oracle's own layout (``outputs.json``, ``tensors.safetensors``), so one
view reads both. ``rust_tool`` names the environment variable holding the Rust binary; when it is
unset and no built binary is found, the runner exits 3 ("not built yet").
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compare as cmp
from parity_common import load_json

EMBED_MODELS = [
    'embed-minilm-l6', 'embed-minilm-l12', 'embed-multiqa-minilm', 'embed-paraphrase-multi',
    'embed-mpnet', 'embed-distilroberta', 'embed-distiluse',
]  # fmt: skip # hand-aligned literal layout
GLINER_THRESHOLD = 0.4  # DEFAULT_REDACTION_PII_CONFIDENCE (core/redaction_defaults.py)
NEIGHBOURS = ('queries', 'chunks', 10)


def _outputs(directory: Path) -> dict[str, Any]:
    doc: dict[str, Any] = load_json(directory / 'outputs.json')
    return doc


def view_toxicity(directory: Path) -> dict[str, Any]:
    """Per item id, the toxicity scores plus the ``toxic`` verdict (None when unscored)."""
    items = _outputs(directory)['items']
    return {
        i['id']: (None if i['scores'] is None else {**i['scores'], 'toxic': i['toxic']})
        for i in items
    }


def view_rerank(directory: Path) -> dict[str, dict[str, float]]:
    """Per query, the reranker logit of each candidate id."""
    pools = _outputs(directory)['pools']
    return {p['query']: dict(zip(p['ids'], p['logits'], strict=True)) for p in pools}


def view_embed(directory: Path) -> dict[str, Any]:
    """The embedding tensors stored in ``directory``."""
    from safetensors.numpy import load_file

    return dict(load_file(str(directory / 'tensors.safetensors')))


def view_gender(directory: Path) -> dict[str, dict[str, Any]]:
    """Per ``recording/speaker``, the gender label and each clip's female and male probabilities."""
    out = {}
    for s in _outputs(directory)['speakers']:
        clips = [[c['probs']['female'], c['probs']['male']] for c in s['clips']]
        out[f'{s["recording"]}/{s["speaker"]}'] = {'label': s['label'], 'clips': clips}
    return out


def view_gliner(directory: Path) -> dict[str, list[list[Any]]]:
    """Per item id, the GLiNER recognizer rows only."""
    return {
        row['id']: [r for r in row['results'] if r[4] == 'GLiNERRecognizer']
        for rows in _outputs(directory)['sets'].values()
        for row in rows
    }


def view_presidio(variant: str) -> Callable[[Path], dict[str, list[list[Any]]]]:
    """Build a view of one Presidio ``variant``: per item id, that variant's rows."""

    def view(directory: Path) -> dict[str, list[list[Any]]]:
        return {
            row['id']: row[variant] for rows in _outputs(directory)['sets'].values() for row in rows
        }

    return view


def view_nlp(directory: Path) -> dict[str, Any]:
    """Per item id, the NLP pipeline row."""
    return {row['id']: row for rows in _outputs(directory)['nlp'].values() for row in rows}


def view_vad_probs(directory: Path) -> dict[str, dict[str, float]]:
    """Per recording, the speech probability of each 512-sample frame, keyed by frame index."""
    files = _outputs(directory)['files']
    return {n: {str(i): p for i, p in enumerate(f['probs'])} for n, f in files.items()}


def view_vad_regions(directory: Path) -> dict[str, Any]:
    """Per recording, the detected speech regions."""
    return {n: f['regions'] for n, f in _outputs(directory)['files'].items()}


def _scores(view: Callable, **kw: Any) -> list[tuple[str, Callable, dict[str, Any]]]:
    return [('scores', view, kw)]


_TOX = {'abs_tol': 2e-3, 'thresholds': (0.5, 0.7, 0.9), 'tie_tol': 2e-3}
_RERANK = {'abs_tol': 2e-2, 'gap_tol': 2e-2}
_VAD = {'abs_tol': 1e-4, 'thresholds': (0.5,), 'tie_tol': 1e-4}  # plan 3.1 row 4
_PRESIDIO = {'threshold': 0.0, 'score_tol': 1e-9, 'tie_tol': 0.0}

# target -> everything the runner needs. ``model_dir`` names the oracle cache directory (the model id
# the oracle was run for); ``oracle`` is the script and ``oracle_args`` its model selector.
TARGETS: dict[str, dict[str, Any]] = {
    'toxicity-en': {
        'oracle': 'oracle_toxicity.py', 'oracle_args': ['--model', 'toxicity-en'],
        'model_dir': 'toxicity-en', 'tier': 'A', 'rust_tool': 'OT_ENCODER_BENCH',
        'comparisons': _scores(view_toxicity, **_TOX),
    },
    'toxicity-multi': {
        'oracle': 'oracle_toxicity.py', 'oracle_args': ['--model', 'toxicity-multi'],
        'model_dir': 'toxicity-multi', 'tier': 'B', 'rust_tool': 'OT_ENCODER_BENCH',
        'comparisons': _scores(view_toxicity, **_TOX),
    },
    **{
        name: {
            'oracle': 'oracle_rerank.py', 'oracle_args': ['--model', name], 'model_dir': name,
            'tier': 'A', 'rust_tool': 'OT_ENCODER_BENCH',
            'comparisons': [('order', view_rerank, _RERANK)],
        }
        for name in ('rerank-en', 'rerank-multi')
    },
    **{
        name: {
            'oracle': 'oracle_embed.py', 'oracle_args': ['--model', name], 'model_dir': name,
            'tier': 'A', 'rust_tool': 'OT_ENCODER_BENCH',
            'comparisons': [('cosine', view_embed, {'min_cosine': 0.9999, 'neighbours': NEIGHBOURS})],
        }
        for name in EMBED_MODELS
    },
    'gender': {
        'oracle': 'oracle_gender.py', 'oracle_args': [], 'model_dir': 'gender', 'tier': 'A',
        'rust_tool': 'OT_ENCODER_BENCH',
        'comparisons': [('labels', view_gender, {'prob_tol': 2e-3})],
    },
    'gliner-pii': {
        'oracle': 'oracle_gliner.py', 'oracle_args': [], 'model_dir': 'gliner-pii', 'tier': 'A',
        'rust_tool': 'OT_ENCODER_BENCH',
        'comparisons': [
            ('spans', view_gliner, {'threshold': GLINER_THRESHOLD, 'score_tol': 2e-3, 'tie_tol': 2e-3})
        ],
    },
    'presidio-patterns': {
        'oracle': 'oracle_presidio.py', 'oracle_args': [], 'model_dir': 'spacy-en-core-web-sm',
        'tier': 'A', 'rust_tool': 'OT_SPACY_EXAMPLE',
        'comparisons': [('spans', view_presidio('patterns'), _PRESIDIO)],
    },
    'presidio-full': {
        'oracle': 'oracle_presidio.py', 'oracle_args': [], 'model_dir': 'spacy-en-core-web-sm',
        'tier': 'A', 'rust_tool': 'OT_SPACY_EXAMPLE',
        'comparisons': [('spans', view_presidio('full'), _PRESIDIO)],
    },
    'spacy-nlp': {
        'oracle': 'oracle_presidio.py', 'oracle_args': [], 'model_dir': 'spacy-en-core-web-sm',
        'tier': 'A', 'rust_tool': 'OT_SPACY_EXAMPLE',
        'comparisons': [('exact', view_nlp, {})],
    },
    'silero-vad': {
        'oracle': 'oracle_vad.py', 'oracle_args': [], 'model_dir': 'silero-vad', 'tier': 'A',
        'rust_tool': 'OT_VAD_PARITY',
        'comparisons': [('scores', view_vad_probs, _VAD), ('exact', view_vad_regions, {})],
    },
}  # fmt: skip # hand-aligned literal layout

_KINDS: dict[str, Callable[..., dict]] = {
    'scores': cmp.compare_scores,
    'order': cmp.compare_order,
    'cosine': cmp.compare_cosine,
    'spans': cmp.compare_spans,
    'labels': cmp.compare_labels,
    'exact': cmp.compare_exact,
}


def run(target: str, oracle_dir: Path, rust_dir: Path) -> list[dict]:
    """Every comparison of ``target`` between the two output directories."""
    results = []
    for kind, view, params in TARGETS[target]['comparisons']:
        results.append(_KINDS[kind](view(oracle_dir), view(rust_dir), **params))
    return results


def main() -> int:
    """List the parity targets, tab separated."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument(
        '--list', action='store_true', help='print target, oracle, args, dir, tier, tool'
    )
    parser.parse_args()
    for name, t in TARGETS.items():
        print(
            '\t'.join(
                [
                    name,
                    t['oracle'],
                    ' '.join(t['oracle_args']) or '-',
                    t['model_dir'],
                    t['tier'],
                    t['rust_tool'],
                ]
            )
        )
    return 0


if __name__ == '__main__':
    sys.exit(main())
