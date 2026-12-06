#!/usr/bin/env python3
r"""Run a leg of the Rust engine paper's benchmark, and analyse the results.

Plan: docs/design/v080_research_benchmark_plan.md (section 11.0 is the schedule that is executed).
Every command takes ``--dry-run``, which prints each step and runs nothing. Run with the repo venv
(``backend/venv/bin/python``) from any checkout that has this script; the stacks are started from the
``paper-v070`` and ``paper-v080`` worktrees under the main checkout's ``.claude/worktrees/``.

Accuracy legs (GPU 1, shared lock; one command per leg)::

    flock -o -s ~/host-coord/heavy.lock nice -n 19 \\
        backend/venv/bin/python scripts/paper_benchmark.py run --leg A-C

    legs: A-C A-B A-A A-Bfp16.  A small selection: --set paper_timing_t3 --only IS1009a

Timing windows (exclusive lock, booked by relay; one command per window)::

    flock -o ~/host-coord/heavy.lock backend/venv/bin/python scripts/paper_benchmark.py window --window W1

Analysis (CPU only, no lock)::

    paper_benchmark.py stats      # docs/benchmark-results/v080/paper/stats.json
    paper_benchmark.py numbers --stats <stats.json>
    paper_benchmark.py figures --stats <stats.json>
    paper_benchmark.py manifest   # model table from engine/models/manifest.toml
"""

from __future__ import annotations

import sys

from paper_bench.cli import main

if __name__ == '__main__':
    sys.exit(main())
