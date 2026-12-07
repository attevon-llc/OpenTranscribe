#!/usr/bin/env python3
"""Score an engine's words against a reference: WER, cpWER, WSER and word timing (issue #880).

CPU only, no model, no network: it reads ``ot-parity-hyp/v1`` hypotheses and ``ot-parity-ref/v1``
references and writes one ``ot-parity-score/v1`` file (see ``scripts/parity/report.py`` for the
metric names and units). Same inputs give byte-identical output.

    python3 scripts/score_asr_parity.py --hyp HYP_DIR --ref REF_DIR --out scores_asr.json \\
        [--recordings ES2004a,ES2004b]

``--normalizer whisper --whisper-spelling english.json`` adds ``wer_whisper``: the WER after the
Whisper English text normaliser (spelling map from ``openai/whisper``'s ``normalizers/english.json``,
pinned by the caller); the repo's own normalisation stays the one every gate reads.

``--hyp``/``--ref`` take one JSON file or a directory of them. Both sides are cropped to the
reference's scored region clipped to the hypothesis audio duration, so a clip scored against a
longer reference is not penalised for audio it never had. Exit 0 on success (this tool only
scores; ``scripts/parity_gate.py`` decides pass/fail), 2 on bad input.
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity import asr_metrics, report
from parity.cli_common import run
from parity.schema import Hypothesis, Reference


def whisper_normalizer(spelling_path: Path) -> Callable[[str], str]:
    """``EnglishTextNormalizer`` (transformers) built on the spelling map in ``spelling_path``."""
    from transformers.models.whisper.english_normalizer import EnglishTextNormalizer

    return EnglishTextNormalizer(json.loads(spelling_path.read_text(encoding='utf-8')))


def score(
    system: str, pairs: dict[str, tuple[Reference, Hypothesis]], args: Namespace
) -> dict[str, Any]:
    if args.normalizer == 'whisper' and not args.whisper_spelling:
        raise ValueError('--normalizer whisper needs --whisper-spelling')
    normalise = whisper_normalizer(args.whisper_spelling) if args.normalizer == 'whisper' else None
    counts = {
        rid: asr_metrics.count_recording(ref, hyp, normalise) for rid, (ref, hyp) in pairs.items()
    }
    return report.score_document(
        'asr',
        system,
        aggregate=asr_metrics.summarize(list(counts.values())),
        recordings={rid: asr_metrics.summarize([c]) for rid, c in counts.items()},
        regions={rid: c.region for rid, c in counts.items()},
        options={'normalizer': 'whisper'} if normalise else None,
    )


def add_args(ap: Any) -> None:
    """The normaliser options of this scorer."""
    ap.add_argument(
        '--normalizer',
        choices=('repo', 'whisper'),
        default='repo',
        help='whisper adds the wer_whisper metric (needs --whisper-spelling)',
    )
    ap.add_argument(
        '--whisper-spelling', type=Path, help='english.json spelling map of the Whisper normaliser'
    )


def main(argv: list[str] | None = None) -> int:
    return run(__doc__ or '', argv, score, extra_args=add_args)


if __name__ == '__main__':
    sys.exit(main())
