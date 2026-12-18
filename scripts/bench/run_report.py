#!/usr/bin/env python3
r"""A human-readable report of labelled benchmark runs: accuracy beside speed (issue #880 tooling).

Reads run directories written by ``scripts/bench/stack-app-runs.py upload`` (``run.json``, ``hyp/``,
``vram.tsv``) and the ``ot-parity-score/v1`` files of the paper pipeline, and writes ``report.md``,
``report.html`` and ``report.json`` into ``--out``. It computes no metric.

    # score a run against its references (the scorer CLIs, paper options), then report
    python3 scripts/bench/run_report.py --run v0.6.1=RUN_DIR_A --run v0.7.0=RUN_DIR_B \
        --ref REF_DIR --out report_dir [--rttm-root ROOT]
    # report from score files that already exist (e.g. the paper's results, label = system id)
    python3 scripts/bench/run_report.py --run C=RUN_DIR --scores SCORES_DIR --out report_dir

The first ``--run`` is the baseline of the comparison table. Scores are written to
``<out>/scores/scores_<label>_run_<dataset>_<kind>.json`` when ``--ref`` is given. A recording with no
reference gets speed only; a missing input prints ``n/m`` (not measured). Exit 2 on bad input.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity.run_data import load_run
from parity.run_render import render_html, render_markdown
from parity.run_report_doc import build_method, build_report, build_run
from parity.run_scoring import ScoreSet, read_scores, write_scores
from parity.run_sections import build_sections
from parity.schema import SchemaError

REPO = Path(__file__).resolve().parents[2]
TITLE = 'Benchmark run report'
_LABELLED = re.compile(r'^([\w.\-]+)=(.+)$')


def parse_run(spec: str) -> tuple[str, Path]:
    """``LABEL=DIR`` or ``DIR`` (the label is then the directory name)."""
    match = _LABELLED.match(spec)
    if match:
        return match.group(1), Path(match.group(2))
    path = Path(spec)
    return path.name, path


def main(argv: list[str] | None = None) -> int:
    """Write ``report.md``, ``report.html`` and ``report.json``; exit 2 on bad input."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument(
        '--run', action='append', required=True, help='run dir, or LABEL=DIR (repeatable)'
    )
    ap.add_argument('--ref', type=Path, help='ot-parity-ref/v1 dir: score the runs first')
    ap.add_argument('--scores', type=Path, help='existing score files (default: <out>/scores)')
    ap.add_argument('--rttm-root', type=Path, help='base for relative turns_rttm of the references')
    ap.add_argument('--out', type=Path, required=True, help='directory for report.md/html/json')
    args = ap.parse_args(argv)
    specs = [parse_run(s) for s in args.run]
    if len({label for label, _ in specs}) != len(specs):
        print('error: run labels must be unique', file=sys.stderr)
        return 2
    scores_dir = args.scores or args.out / 'scores'
    try:
        docs = []
        for label, path in specs:
            run = load_run(label, path)
            errors: dict[str, str] = {}
            if args.ref:
                errors = write_scores(path, args.ref, scores_dir, label, args.rttm_root)
            scores = read_scores(scores_dir, label) if scores_dir.is_dir() else ScoreSet()
            docs.append(build_run(run, scores, errors))
    except (SchemaError, OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    report = build_report(docs, build_method(REPO))
    sections = build_sections(report)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'report.md').write_text(render_markdown(TITLE, sections), encoding='utf-8')
    (args.out / 'report.html').write_text(render_html(TITLE, sections), encoding='utf-8')
    (args.out / 'report.json').write_text(
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + '\n', encoding='utf-8'
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
