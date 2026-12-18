#!/usr/bin/env python3
r"""Score a speaker clustering against participant labels (plan row X-3; B-cubed, purity, ARI).

CPU only, no model, no network. ``--labels`` are speaker-bank ``*.rows.jsonl`` files (or a
directory of them) whose rows carry the gold ``participant_id`` and the ``speech_s`` weight;
``--hyp`` is an ``ot-parity-cluster-hyp/v1`` clustering of the same rows
(``scripts/bench/parity/cluster_io.py``). Writes one ``ot-parity-score/v1`` file, ``kind: cluster``;
metric names, definitions and citations: ``scripts/bench/parity/cluster_metrics.py``.

    backend/venv/bin/python scripts/bench/score_cluster_parity.py \\
        --labels benchmark/speaker_bank/sets/<key_id> --hyp clusters.json --out scores_cluster.json

``aggregate`` scores every item together (a cluster spans recordings). Each recording's entry holds
the B-cubed means over its own items, measured against the whole clustering. Rows without a
participant are left out and counted in ``aggregate.unlabelled_rows``. Exit 0 on success (the gate
is ``scripts/bench/parity_gate.py``), 2 on bad input.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
from parity import cluster_io, cluster_metrics, report
from parity.cli_common import EXIT_INPUT
from parity.schema import SchemaError


def score(paired: cluster_io.Paired, system: str) -> dict[str, Any]:
    """The ``ot-parity-score/v1`` document of one clustering."""
    aggregate = cluster_metrics.summarize(paired.gold, paired.pred, paired.speech_s)
    aggregate['unlabelled_rows'] = report.metric(float(paired.unlabelled), len(paired.gold))
    recording = np.asarray(paired.recording)
    per_recording = {
        rid: cluster_metrics.summarize(
            paired.gold, paired.pred, paired.speech_s, mask=recording == rid
        )
        for rid in sorted(set(paired.recording))
    }
    return cast(
        dict[str, Any], report.score_document('cluster', system, aggregate, per_recording, {})
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Score the hypothesis against the labels and write the score document."""
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('--labels', type=Path, nargs='+', required=True, help='bank rows.jsonl files')
    ap.add_argument('--hyp', type=Path, required=True, help='ot-parity-cluster-hyp/v1 file')
    ap.add_argument('--out', type=Path, required=True, help='ot-parity-score/v1 file to write')
    args = ap.parse_args(argv)
    try:
        rows = cluster_io.load_label_rows(args.labels)
        hyp = cluster_io.load_cluster_hypothesis(args.hyp)
        doc = score(cluster_io.pair(rows, hyp), hyp.system)
    except (SchemaError, OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return cast(int, EXIT_INPUT)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report.dumps(doc), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
