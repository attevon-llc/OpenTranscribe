#!/usr/bin/env python3
r"""Score an engine's words against a reference: WER, cpWER, WSER and word timing (issue #880).

CPU only, no model, no network: it reads ``ot-parity-hyp/v1`` hypotheses and ``ot-parity-ref/v1``
references and writes one ``ot-parity-score/v1`` file (see ``scripts/bench/parity/report.py`` for the
metric names and units). Same inputs give byte-identical output.

    python3 scripts/bench/score_asr_parity.py --hyp HYP_DIR --ref REF_DIR --out scores_asr.json \
        [--recordings ES2004a,ES2004b]

``--normalizer whisper`` adds ``wer_whisper``: the WER after the Whisper English text normaliser
(``transformers``' ``EnglishTextNormalizer`` on the spelling map vendored from ``openai/whisper`` at a
pinned commit, ``parity/data/whisper_normalizer/``; ``--whisper-spelling`` names another map); the
repo's own normalisation stays the one every gate reads. ``--tcpwer-collar 5`` adds ``tcpwer``.

``--hyp``/``--ref`` take one JSON file or a directory of them. Both sides are cropped to the
reference's scored region clipped to the hypothesis audio duration, so a clip scored against a
longer reference is not penalised for audio it never had. Exit 0 on success (this tool only
scores; ``scripts/bench/parity_gate.py`` decides pass/fail), 2 on bad input.
"""

from __future__ import annotations

import hashlib
import json
import sys
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity import asr_metrics, report
from parity.cli_common import run
from parity.schema import Hypothesis, Reference

PINNED_SPELLING = (
    Path(__file__).resolve().parent / 'parity' / 'data' / 'whisper_normalizer' / 'english.json'
)


def whisper_normalizer(spelling_path: Path) -> Callable[[str], str]:
    """``EnglishTextNormalizer`` (transformers) built on the spelling map in ``spelling_path``."""
    from transformers.models.whisper.english_normalizer import EnglishTextNormalizer

    normalizer: Callable[[str], str] = EnglishTextNormalizer(
        json.loads(spelling_path.read_text(encoding='utf-8'))
    )
    return normalizer


def score(
    system: str, pairs: dict[str, tuple[Reference, Hypothesis]], args: Namespace
) -> dict[str, Any]:
    """Score the hypotheses against the references and return the report document."""
    normalise = None
    options: dict[str, Any] = {}
    if args.normalizer == 'whisper':
        spelling = args.whisper_spelling or PINNED_SPELLING
        normalise = whisper_normalizer(spelling)
        options = {
            'normalizer': 'whisper',
            'whisper_spelling_sha256': hashlib.sha256(spelling.read_bytes()).hexdigest(),
        }
    if args.tcpwer_collar:
        options['tcpwer_collar_s'] = args.tcpwer_collar
    counts = {
        rid: asr_metrics.count_recording(ref, hyp, normalise, args.tcpwer_collar)
        for rid, (ref, hyp) in pairs.items()
    }
    return cast(
        dict[str, Any],
        report.score_document(
            'asr',
            system,
            aggregate=asr_metrics.summarize(list(counts.values())),
            recordings={rid: asr_metrics.summarize([c]) for rid, c in counts.items()},
            regions={rid: c.region for rid, c in counts.items()},
            options=options or None,
        ),
    )


def add_args(ap: Any) -> None:
    """The normaliser options of this scorer."""
    ap.add_argument(
        '--normalizer',
        choices=('repo', 'whisper'),
        default='repo',
        help='whisper adds the wer_whisper metric',
    )
    ap.add_argument(
        '--whisper-spelling',
        type=Path,
        help='spelling map of the Whisper normaliser (default: the pinned english.json)',
    )
    ap.add_argument(
        '--tcpwer-collar',
        type=float,
        help='adds tcpwer: the time-constrained cpWER with this collar in seconds (CHiME-7: 5)',
    )


def main(argv: list[str] | None = None) -> int:
    """Run the ASR parity scorer and return its exit code."""
    return cast(int, run(__doc__ or '', argv, score, extra_args=add_args))


if __name__ == '__main__':
    sys.exit(main())
