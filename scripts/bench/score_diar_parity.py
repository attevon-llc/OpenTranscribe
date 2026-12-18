#!/usr/bin/env python3
r"""Score an engine's speaker turns against a reference RTTM: DER (two collars) and JER (issue #880).

CPU only, no model, no network: reads ``ot-parity-hyp/v1`` hypotheses (their ``turns``) and
``ot-parity-ref/v1`` references (``turns_rttm`` and ``scored_region``) and writes one
``ot-parity-score/v1`` file (metric names and units: ``scripts/bench/parity/report.py``).

    python3 scripts/bench/score_diar_parity.py --hyp HYP_DIR --ref REF_DIR --out scores_diar.json \
        [--recordings ES2004a,ES2004b] [--rttm-root /mnt/nas/datasets/speech]

A relative ``turns_rttm`` is looked up under ``--rttm-root`` and then next to the reference JSON.
Both sides are cropped to the reference's scored region clipped to the hypothesis audio duration
(a 10-minute clip scored against a 66-minute reference would otherwise read DER ~0.86 for any
engine). DER uses pyannote's ``collar`` parameter (0.25 means 0.125 s each side of a reference
boundary); overlap is always scored. ``--ref-turns words`` scores against turns built from the
reference word times (the BUT ``only_words`` construction, see ``parity/diar_metrics.py``) instead
of the segment-based RTTM; the document then carries ``options.ref_turns = "words"``. Exit 0 on success (this tool only scores;
``scripts/bench/parity_gate.py`` decides pass/fail), 2 on bad input.
"""

from __future__ import annotations

import sys
from argparse import Namespace
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity import diar_metrics, report
from parity.cli_common import run
from parity.schema import Hypothesis, Reference

DEFAULT_RTTM_ROOT = Path('/mnt/nas/datasets/speech')


def score(
    system: str, pairs: dict[str, tuple[Reference, Hypothesis]], args: Namespace
) -> dict[str, Any]:
    """Score the diarization hypotheses against the reference turns."""
    counts = {}
    for rid, (ref, hyp) in pairs.items():
        roots = [args.rttm_root] + ([ref.source_dir] if ref.source_dir else [])
        counts[rid] = diar_metrics.count_recording(ref, hyp, roots, ref_turns=args.ref_turns)
    return cast(
        dict[str, Any],
        report.score_document(
            'diar',
            system,
            aggregate=diar_metrics.summarize(list(counts.values())),
            recordings={rid: diar_metrics.summarize([c]) for rid, c in counts.items()},
            regions={rid: c.region for rid, c in counts.items()},
            options=None if args.ref_turns == 'rttm' else {'ref_turns': args.ref_turns},
        ),
    )


def main(argv: list[str] | None = None) -> int:
    """Run the diarization parity scorer and return its exit code."""
    return cast(int, run(__doc__ or '', argv, score, extra_args=add_args))


def add_args(ap: Any) -> None:
    """Add the diarization-specific options to the shared scorer parser."""
    ap.add_argument(
        '--rttm-root', type=Path, default=DEFAULT_RTTM_ROOT, help='base for relative turns_rttm'
    )
    ap.add_argument(
        '--ref-turns',
        choices=diar_metrics.REF_TURNS,
        default='rttm',
        help='reference turns from the RTTM (default) or built from the reference words',
    )


if __name__ == '__main__':
    sys.exit(main())
