---
title: Test and Release Pipeline
description: "ot-pipeline: one entry point that runs the existing test and release scripts as one DAG, with resources, host sharing and a per-leg timeline."
---

See also: [Full Application Test Matrix](full-test-matrix.md), [Releasing](releasing.md).

`scripts/pipeline/ot-pipeline` runs the test matrix legs and the release stages as one
dependency graph instead of one after another. It owns no test logic: every leg is an existing
script, listed in `scripts/pipeline/legs.toml`. `test-matrix.sh` and `release.sh` stay runnable
on their own and keep their contracts.

## Modes

| Command | Tree | Runs | Evidence |
|---|---|---|---|
| `ot-pipeline check` | dirty allowed | the legs the changed paths select (see below) | advisory, never evidence |
| `ot-pipeline prep --expect-head <sha>` | clean, HEAD pinned | stage-1 legs, hook shards, `verify`, `build`, `scan`, `test`, the smokes | yes |
| `ot-pipeline round <version> --expect-head <sha>` | clean, HEAD pinned, `VERSION` bumped | everything in `prep`, plus `preflight`, `rehearse` and `3-pki`; stops before `tag` | yes |
| `ot-pipeline plan <mode>` | any | nothing: prints the predicted timeline from each leg's measured median wall (`expected_s` until one is recorded) | no |
| `ot-pipeline explain <leg>` | any | nothing: prints the leg, its dependencies and dependents | no |

Options of the three run modes: `--only <leg,...>` (the legs' dependencies are added),
`--dry-run` (print the expanded commands, run nothing), `--no-reuse`, `--out <dir>` (default
`.test-matrix/pipeline/<utc>-<mode>/`).

Exit codes follow `test-matrix.sh`: 0 pass, 1 a leg failed, 2 misuse, 3 precondition unmet,
4 operator abort, 5 a leg was not measured or not run. A red is never retried into green.

## The leg table

Each `[[leg]]` in `legs.toml` names its command, modes, dependencies, the resources it holds,
its exit-code contract and its bounds. The header of the file documents every key.

- `contract = "standard"`: 0 pass, 3 BLOCKED, 4 ABORT, 5 NOT MEASURED (SKIP), 70 FAIL
  "HARNESS FAILED" (the runner itself broke). `contract = "smoke"`: 0 pass, 4 NOT MEASURED.
  These are the readings `test-matrix.sh` applies.
- `pending = "<reason>"`: the leg cannot run yet. It is reported NOT-RUN with the reason and
  the run exits 5, so a missing step never reads as a pass.
- `matrix = "<id>"`: the test-matrix leg this leg is. A stage-1 leg runs test-matrix's command
  character for character; `test_pipeline_legs_sync.py` fails when the two drift, when a matrix
  leg has no pipeline leg, or when a command names a script that does not exist.

`ot-pipeline --dry-run` refuses (exit 2) a plan in which two legs would run the same command line.

## Hook shards

Legs 1.1 (commit stage) and 1.1b (push stage) are groups. The loader replaces each with one leg per
pre-commit hook, `hooks-commit:<id>` and `hooks-push:<id>`, taken from `scripts/pipeline/hooks.py`, which
reads the same skip lists from `.github/workflows/pre-commit.yml` as `test-matrix.sh` (1.1 skips
`SUPERSEDED_COMMIT_HOOKS`, 1.1b `ENGINE_GATE_HOOKS` and `CHART_GATE_HOOKS`). A shard runs:

```bash
env OT_PRECOMMIT_LOCK=.test-matrix/pipeline/locks/<leg>.lock \
  scripts/dev/safe-precommit.sh run <hook-id> --all-files [--hook-stage pre-push]
```

- **Per-leg lock.** Each shard takes its own `safe-precommit.sh` lock file; with the shared
  default lock the shards would refuse each other. `--all-files` runs never stash the tree.
- **Partition proof.** `test_pipeline_hooks.py` checks, with pre-commit's own loader, that the shards plus
  the skipped hook ids are exactly the hooks of the stage, none twice and none missing. The engine gate
  hooks are not shards (the 1.1e legs run them), nor is `helm-static` (leg 1.11 runs its script).
- **The group verdict.** A group passes only when every shard passed. Its `status.tsv` row
  (`1.1b PASS <commit>`) is the frontend proof `release.sh test` re-checks (`OT_FRONTEND_PROVEN_BY`).

**One check, one leg.** A later leg reads an earlier leg's `status.tsv` row (`proof_env`) instead of
repeating its check, and re-checks the row (clean tree, HEAD, PASS), so a stale value only costs the skip.
`test` runs after 1.1b and skips the frontend phase on its row. `verify` runs after 1.6, 1.9 and 1.1b and
records the deployment matrix, the dependency audit and the docs build from their rows
(`OT_DEPLOYMENTS_PROVEN_BY`, `OT_AUDIT_PROVEN_BY`, `OT_DOCS_PROVEN_BY`); run alone it runs them. Legs 1.2
and 1.10 stay beside `test` on purpose: they run on the host venv (Python 3.12) before any image exists,
`test` inside the built image (Python 3.13), so each proves what the other cannot.

## The checkout belongs to the run

`prep` and `round` read the pinned commit from the working tree, so nothing else may write it
while they run:

- they refuse to start while `.git/index.lock` exists or another `safe-precommit.sh` run holds
  the checkout's lock, and they hold that lock for the whole run;
- after every leg they compare HEAD and `git status`; if either changed (a plain `git commit`
  stashes and moves HEAD), that leg FAILs as "not evidence" and no further leg starts. Commit in
  another worktree while a run is in progress.

## Resources and scheduling

The scheduler starts each ready leg as soon as its resources are free, legs above 8 cores and browser legs first, then the longest chain first:

| Resource | Meaning |
|---|---|
| `cpu` + `track` | cores taken from a CPU track (`[tracks]`: A 0-15, B 16-25, C 26-37, D 38-47); pinned tracks run the leg under `taskset -c`, and a leg that names no track takes a pinned one. A round's rehearsal is one `rh-<scenario>` leg per scenario, two cores of D each, so several run at once: all wait for `3-pki` to end (a scenario stack going up or down is network churn under a browser phase), those with no GPU card (`D`, `C`, `O`, `A-tiny`, which installs with `--cpu`) also wait for `test`, and `rh-H` waits for no other scenario (`gpu:card` gives it a card of its own) |
| `gpu`, `gpu:N`, `gpu:shards`, `gpu:card+1`, `gpu:card` | one GPU slot, one slot on each of N distinct booked cards, as many slots (4, 2 or 1) as the pool holds (several on one card allowed: each shard is its own stack), every slot of one card plus one slot of another (for a model server that takes most of a card beside an engine; no leg uses it today), or every slot of one wholly free card and no other, the card with the fewest slots first (scenario H: `install-gpu.sh` refuses a card any other process uses). A slot is `own` (the card's engine profile) or `lazy` (the A6000's third, which runs the lazy profile, [details](release-test-shards.md)): only `gpu:shards` takes a lazy slot, own ones first, and `gpu:card+1` and `gpu:card` hold the whole card; every other leg takes an own slot. A leg's `after` list is ordering only (those legs must have ended, whatever their verdict) and holds no resource. The cards are `OT_GPU_BOOKED` (default `1,2`: GPU 1 one own slot, GPU 2 two own and one lazy, so `test` runs 4 shards); `OT_PIPELINE_GPU_SLOTS` (`card:own[+lazy],...`) overrides cards and slots, for tests |
| `stock` | the stock container names and ports; one leg at a time |
| `docker-build` | one image build at a time |
| `browser` | a Playwright phase (see below) |
| `release-gate` | a `release.sh` stage that the fresh-stack competitor check refuses to run beside another |
| `ports:<block>` | a port block; one leg at a time |

A leg whose resources can never be met (for example `gpu:2` with one booked card, however many
slots that card has) is NOT-RUN with the reason, never left waiting.

## Sharing the host

`prep` and `round` follow the host-coordination protocol (directory `OT_HOST_COORD_DIR`,
default `host-coord` in the home directory):

- the whole run holds `heavy.lock` shared, waiting at most `OT_PIPELINE_LOCK_WAIT_S` (3600 s)
  for it, runs at `nice 19`, and appends one line to `overlap.owner` that it removes at the end.
  The line states the cores the run may really pin: the sum over the tracks in
  `OT_PIPELINE_TRACKS` (default all four; a leg that names a track outside the list is refused,
  exit 2). With another project active, set `OT_PIPELINE_TRACKS=A,B`;
- `--exclusive` (on `prep` and `round`) takes `heavy.lock` exclusively with the same bounded
  wait, does not nice, uses every track whatever `OT_PIPELINE_TRACKS` says, and writes
  `EXCLUSIVE OT <mode> until <utc>` (window `OT_PIPELINE_EXCLUSIVE_HOURS`, default 6) instead of
  the shared line. The line is removed at the end, also on SIGTERM;
- GPU 0 is never in the default pool (`OT_GPU_BOOKED` defaults to `1,2`). Booking `0` needs
  `OT_GPU0_RELAY_REF` (exit 2 without it). Before the first GPU leg the run reads, and only reads,
  `nvidia-smi --query-compute-apps` and `docker ps`: a compute process on GPU 0, or a running
  container named or imaged `tritonserver`, `b3c` or `diar-server`, drops GPU 0 from the pool and
  puts one line in `verdict.txt`. Nothing is stopped or signalled;
- a `browser` leg starts only when the 1-minute load is below `RELEASE_TEST_MAX_LOAD` (40) and
  writes `NO-OVERLAP OT <leg> until <utc>` (at most 90 minutes) while it runs;
- legs above 8 cores do not start while a browser leg runs, and a browser leg whose timeout exceeds the 30 minute wait below starts only after the ready ones (so `test` cannot hold `1.2`; this gate, not the test's own ceiling, is the load authority);
- legs above 4 cores, GPU legs and browser legs wait while another project's `NO-OVERLAP`
  line is present.

Each of these waits is bounded (30 minutes); a leg still held after it is BLOCKED with the
reason. Each leg also runs under its `timeout_s`: on expiry its process group gets SIGTERM and a
grace period, and the leg FAILs. Nothing in the pipeline sends SIGKILL: a CUDA process killed
that way can wedge its GPU.

## What a run leaves

| File | Contents |
|---|---|
| `timeline.tsv` | leg, start_utc, end_utc, wall_s, verdict (PASS FAIL SKIP BLOCKED ABORT REUSED NOT-RUN), resources, key, reused_from, note (why a leg did not pass) |
| `status.tsv` | test-matrix's 4 columns (leg, verdict, commit, seconds); a reused leg is `PASS` plus `reused_from=<run>` |
| `load.tsv` | every 30 s (`OT_PIPELINE_LOAD_INTERVAL_S`): 1-minute load, used RAM, GPU memory per card and per process |
| `<leg>.log` | the leg's own output; a leg that exits non-zero with no output gets one line from the runner saying why |
| `verdict.txt` | the overall verdict, the count per verdict, and the reason of every leg that did not pass |

Rows are appended as each leg ends, so an interrupted run still shows what finished. On an
interrupt, running legs are recorded ABORT and legs that never started NOT-RUN.

## What is wired

- The smoke legs `2b`, `2c` and `2d` (and the pipeline-only `2e`, the [model matrix](./model-matrix-leg.md): one card, its checks come first) each run `scripts/test/smoke-on-built.sh <leg> <version>`: it starts a
  `--fresh` stack on the leg's own port block (`smoke-b`, `smoke-c`, `smoke-d`, offsets from
  `scripts/lib/port_blocks.py`) from the built images (`--local-images`), runs the existing smoke against it,
  and always removes the stack from an `EXIT` trap with `--keep-images`, so later legs keep the images. The
  exit code is the smoke's (0 pass, 4 not measured). `2b` adds `--gpu-scale` on the granted cards, `2d`
  starts the lite (CPU-only) profile. `llm-real` (`smoke-on-built.sh llm`) runs the full pipeline smoke on one card with the LLM provider set to Anthropic, key read by name from the main `.env` (no key: NOT MEASURED); the local vLLM is the opt-in `llm-local` mode, no leg ([detail](./testing.md)). The pipeline-only `speed` leg (`smoke-on-built.sh speed`, port block `speed`, one card) is the preliminary speed benchmark with a regression floor ([detail](./speed-leg.md)).
- `3-pki` runs on the `pki` port block of its own fresh stack with one GPU slot, not the stock names.
- `l2-closure` (prep, after the `1.1e` legs) runs `cache.py closure` over the cargo dep-info files and
  demotes the engine leg's result key from L2 to L1 when the build read a file outside its globs;
  the failure shows in `verdict.txt`. The helm leg `1.11` has no closure check yet:
  `deploy/helm/tests/static.sh` has no `--print-inputs` to take its inputs from.

### Exclusive mode and one card

`release-gate` and `stock` legs run alone against the shared names. The default pool is GPU 1 and GPU 2
(`OT_GPU_BOOKED=1,2`), so a `gpu:2` leg such as `2b` has two distinct cards (two slots of one A6000 never
place it). With one booked card (`OT_GPU_BOOKED=1`) it is NOT-RUN with that reason and `prep` exits 5; the
single-card legs still run. `smoke-on-built.sh 2b` exits 4 (not measured) when given fewer than two
distinct cards. `OT_PIPELINE_GPU_SLOTS=1:1,2:2+1` (own+lazy) overrides the cards and slots, for tests.

### Environment of a leg

| Variable | Meaning |
|---|---|
| `OT_PIPELINE_GPU_SLOTS` | input: booked cards and slots, `card:own[+lazy],...`; a `gpu:shards` leg gets `OT_TEST_SHARD_CARDS` and `OT_TEST_SHARD_KINDS` |
| `OT_PIPELINE_LEG`, `OT_PIPELINE_OUT` | set for every leg: its id and the run directory |
| `OT_PIPELINE_GPU_CARDS` | read by `smoke-on-built.sh`: the granted cards, a space list (default `1 2` for `2b`, `1` for `2e`, `speed` and `llm`) |
| `OT_ARTIFACTS_DIR` | read by `scripts/lib/artifacts-dir.sh`: where a runner writes its artifacts |
| `OT_SMOKE_OPENTR` | tests only: the `opentr.sh` that `smoke-on-built.sh` calls |

## Check mode: the changed paths pick the legs

`check` takes the paths changed since the merge-base with the upstream (`OT_CHECK_BASE` overrides it; without
either, only the working tree counts): commits, edits and untracked files. `scripts/pipeline/impact.toml` maps
them to legs, as Turborepo's inputs select tasks. A path selects the legs of every `[[rule]]` it matches; a path
no rule matches selects its top folder's full set; a `[[global]]` path (lock files, `conftest.py`, Dockerfiles,
compose files, `scripts/lib/**`, the hook config) selects its area's full set, or every area's. `check-hooks`
(pre-commit on the changed files, both stages) runs for any change. The legs are existing commands: `run-backend-tests.sh --affected`,
`vitest related --run`, and the static legs `1.6`, `1.8` and `1.11`; an engine change runs the engine
hooks (`check-hooks`) and no other leg. `check` starts no
stack, writes no result record and no durations; the smoke a stack would give runs in `prep`'s `test`
leg. `--only` runs the named legs whatever changed.

## Measured durations

After every `prep` and `round`, each PASS leg's wall goes into `.test-matrix/pipeline/durations.json`
(median of the last three) and `plan` reads it in place of `expected_s`. `prep --store-durations`
also makes the shard runners pass pytest-split `--store-durations` (`OT_TEST_STORE_DURATIONS=1`).

## Upgrade-source images

Leg `prewarm-from` (round) runs `scripts/pipeline/prewarm.py`: it pulls the backend and frontend image of
each Scenario B upgrade source the host lacks, so no scenario downloads. A held image is pulled again only
when it differs from the id recorded in `.test-matrix/pipeline/prewarm.json`.
