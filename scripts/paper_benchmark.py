#!/usr/bin/env python3
r"""Run a leg of the Rust engine paper's benchmark, and analyse the results.

The research benchmark design notes (section 11.0 is the schedule that is executed).
Every command takes ``--dry-run``, which prints each step and runs nothing. Run with the repo venv
(``backend/venv/bin/python``) from any checkout that has this script; the stacks are started from the
``paper-v070*`` and ``paper-v080`` worktrees under the main checkout's ``.claude/worktrees/`` (created
on first use; each v0.7.0 system gets its own ``.env``).

Accuracy legs (GPU 1, shared lock; one command per leg; ``HOST_COORD_DIR`` is the optional
shared host lock directory, see ``paper_bench/hostcheck.py``)::

    flock -o -s "$HOST_COORD_DIR/heavy.lock" nice -n 19 \\
        backend/venv/bin/python scripts/paper_benchmark.py run --leg A-C

    legs: A-C A-B A-A A-Bfp16 A-pk.  A small selection: --set paper_timing_t3 --only IS1009a
    --forced-alignment en switches CTC alignment on (engine systems; results go to <leg>-align)

Timing windows (exclusive lock, booked ahead; one command per window, W1..W13)::

    flock -o "$HOST_COORD_DIR/heavy.lock" backend/venv/bin/python scripts/paper_benchmark.py window --window W1

    paper_benchmark.py list    # every leg id and every window with its sessions
    paper_benchmark.py run --leg M-1 | B-1 | <any session leg> [--window Wn]   # one leg on its own

Model ladder (every speech model with diarization on AMI and ICSI; recipe: scripts/notes/model-ladder.md)::

    paper_benchmark.py ladder plan                 # every leg, its state and the estimated GPU time
    paper_benchmark.py ladder run [--dry-run]      # the legs without results, one stack at a time
    paper_benchmark.py ladder report               # rankings, card-size view and charts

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
