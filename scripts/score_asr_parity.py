#!/usr/bin/env python3
"""Score an engine's words against a reference: WER, cpWER, WSER and word timing (issue #880).

CPU only, no model, no network: it reads ``ot-parity-hyp/v1`` hypotheses and ``ot-parity-ref/v1``
references and writes one ``ot-parity-score/v1`` file (see ``scripts/parity/report.py`` for the
metric names and units). Same inputs give byte-identical output.

    python3 scripts/score_asr_parity.py --hyp HYP_DIR --ref REF_DIR --out scores_asr.json \\
        [--recordings ES2004a,ES2004b]

``--hyp``/``--ref`` take one JSON file or a directory of them. Both sides are cropped to the
reference's scored region clipped to the hypothesis audio duration, so a clip scored against a
longer reference is not penalised for audio it never had. Exit 0 on success (this tool only
scores; ``scripts/parity_gate.py`` decides pass/fail), 2 on bad input.
"""

from __future__ import annotations

import sys
from argparse import Namespace
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity import asr_metrics, report
from parity.cli_common import run
from parity.schema import Hypothesis, Reference


def score(
    system: str, pairs: dict[str, tuple[Reference, Hypothesis]], _args: Namespace
) -> dict[str, Any]:
    counts = {rid: asr_metrics.count_recording(ref, hyp) for rid, (ref, hyp) in pairs.items()}
    return report.score_document(
        'asr',
        system,
        aggregate=asr_metrics.summarize(list(counts.values())),
        recordings={rid: asr_metrics.summarize([c]) for rid, c in counts.items()},
        regions={rid: c.region for rid, c in counts.items()},
    )


def main(argv: list[str] | None = None) -> int:
    return run(__doc__ or '', argv, score)


if __name__ == '__main__':
    sys.exit(main())
