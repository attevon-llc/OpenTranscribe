---
title: "Preliminary speed: pipeline leg speed"
description: "What the speed leg measures on every release round, its regression floor, and the long measurements that stay outside the round."
---

Companion to [the test pipeline](./test-pipeline.md).

Leg `speed` is pipeline-only (no `test-matrix.sh` row). `scripts/test/smoke-on-built.sh speed <version>` starts
one fresh stack on the `speed` port block and one card from the built images, runs
`scripts/bench/prelim-speed.sh --fresh speed --min-xrt 150` against it and always destroys the stack
(`--keep-images`). The benchmark stages six AMI recordings (`AMI_AUDIO_DIR`), runs them solo and then
concurrent through the stack's engine, writes a report and appends one row (date, commit, wall, times real
time, peak VRAM, host load) to `.claude/work/benchmarks/prelim-speed-ledger.tsv`. By hand, with no flags, the
same command measures the running dev stack.

| Outcome | Exit of the leg |
|---|---|
| solo times real time at or above the floor | 0 pass |
| solo below the floor (`OT_SPEED_MIN_XRT`, default 150; measured 224-226x solo on the RTX 3080 Ti) | 4 NOT MEASURED |
| AMI recordings missing on the host (checked before the stack starts) | 4 NOT MEASURED |
| engine not ready, or a file failed in a pass | 1 fail |

## Measurement window (not in the round)

Two measurements take hours each, so the owner runs them in a separate window after the round, never as legs:

- The model ladder (every speech model and precision with diarization on AMI and ICSI, one fresh stack per
  model and precision): `backend/venv/bin/python scripts/bench/paper_benchmark.py ladder plan`, then
  `ladder run --freeze-tag <tag>`, then `ladder report`. Procedure: `scripts/notes/model-ladder.md`.
- The watch-source soak (long-run behaviour on a library; needs `ENABLE_BENCHMARK_TIMING=true` in the stack's
  `.env`): `scripts/bench/stack-app-runs.py soak-monitor --fresh <name> --out OUT --label <l> --source <uuid>`,
  then `soak-report OUT/runs/<l> --fresh <name>`. Procedure: `scripts/notes/soak-watch-source.md`.
