---
title: Full Application Test Matrix
description: The staged local test matrix that sequences existing scripts against a real stack, and how it composes with the release pipeline.
---


See also: [Releasing](releasing.md), [Testing](testing.md), [coverage gaps, build once and CI readiness](./test-matrix-coverage.md).

This is the **local** test matrix: everything worth running against a real stack before you
trust a change, staged so the cheap, CI-safe checks run first and the expensive, GPU-hungry ones
run last. [`scripts/release/release.sh`](releasing.md) is the **release** pipeline — its 12 stages exist
to cut and publish a version, not to re-derive test coverage. The two compose rather than
duplicate: leg 2a *is* `release.sh test <v>`, Stage 3's fresh-install/upgrade/lite legs *are*
`release.sh rehearse <v>`, Stage 4 runs the `scan` stage script, and `verify` runs legs 1.6 and 1.9.
The rest of Stage 1 (both hook tiers, the backend summary, route coverage, migrations, the chart
static checks) no release stage runs. Run this
matrix on a branch before opening a PR; run `release.sh` when you are actually cutting a version.

Every leg here wraps an existing script. This doc does not introduce new test logic — it
sequences `scripts/guards/validate-deployments.sh`, `scripts/test/run-integration-tests.sh`,
`scripts/test/run-auth-e2e.sh`, `scripts/engine/engine-smoke.sh`,
`scripts/release-tests/{test-fresh-install,test-upgrade}.sh`, and `scripts/release/release.sh` itself.
`scripts/test/test-matrix.sh` is a thin dispatcher over exactly this table — see
["Anti-staleness"](#anti-staleness) below.

## `scripts/test/test-matrix.sh` RUNS every leg

**Every stage executes its leg's real command and reports a real verdict.** Stages 2, 3 and 4
once only checked a precondition and wrote a `NOT-MEASURED` placeholder while returning 0, so a
green `all` proved nothing about GPU scaling, auth, PKI, fresh install or upgrade. That is gone.

Five outcomes, and none of them is a placeholder:

| Outcome | Meaning | Run exits |
|---|---|---|
| `PASS` | the leg ran and its own criteria held | `0` |
| `FAIL` | the leg ran and did not pass; the report names the log file | `1` |
| `SKIP` | the leg ran and reported **in its own words** that it could not measure this here — printed with that script's stated reason, counted, and repeated loudly at the end | `0` |
| `BLOCKED` | the leg found a precondition it could not meet | `3` |
| `ABORT` | the leg reported an operator abort (e.g. a declined `I UNDERSTAND` prompt) | `4` |

A run with any `SKIP` prints `A green matrix with skips is not a fully measured one.` — the same
discipline `scripts/guards/audit-tests.py` applies to its DEFERRED count.

`BLOCKED` and `ABORT` exist because collapsing every non-zero into `FAIL` made "the operator said
no" and "the rehearsal found a regression" look identical. `gr_confirmation_gate` in
`scripts/release-tests/lib/guardrails.sh` now exits `4` (it used to `gr_die`, i.e. `1`), and
`scripts/release/65-rehearse.sh` preserves `3`/`4` instead of flattening them — so a rehearsal
nobody agreed to run is no longer recorded as a rehearsal that failed.

**Exit codes are the shared contract** with `scripts/release/release.sh`: `0` pass, `1` gate failed,
`2` misuse, `3` precondition unmet, `4` operator abort. `test-matrix.sh` itself adds `5`
(`EXIT_NOT_MEASURED`): every leg that ran passed, but a smoke leg reported NOT MEASURED, which
must not share an exit code with a fully measured pass. Stage 3 legs additionally require
`--yes`, because they rebuild images and rehearse real deployments for hours.

⚠️ **This repo has two exit-code conventions**, and each leg declares which one its command
follows (the fifth field of `test-matrix.sh`'s `LEGS` table, shown by `--list`):

- `standard` — the contract above. Used by everything except the three smoke scripts.
- `smoke` — `0` pass, `1` check failed, **`4` NOT MEASURED**. Used by `gpu-scale-smoke.sh`,
  `engine-smoke.sh` and `lite-smoke.sh`, whose own headers document it.

So exit `4` means "operator abort" in one and "not measured" in the other. Declaring it per leg
is what lets the dispatcher report a smoke script's honest *"there is no running ot-engine
container"* as a `SKIP` with that reason, instead of misreading it as an abort.
`backend/tests/unit/tooling/test_test_matrix_execution.py` fails if a leg's contract stops matching the
script it wraps, if a leg names a path that does not exist, or if the placeholder ever returns.

Time budget follows from this being real: Stage 1 is minutes, Stage 2 is hours, Stage 3 is hours.
That is the honest cost of the coverage, not a reason to defer it.

## Stage 1 — Static / no live stack

**~6-9 min. CI-safe: needs no GPU and no running stack.**

| # | Command | Pass criterion |
|---|---|---|
| 1 | `scripts/dev/safe-precommit.sh run --all-files` | Exit 0, no `files were modified by this hook`. Runs with `SKIP` set to the workflow's `SUPERSEDED_COMMIT_HOOKS` (the commit-stage hooks leg 1b supersedes, such as `frontend-check`), as CI does. Includes the backend test auditor and its self-test (`audit-tests`, `audit-tests-selftest`; the DEFERRED count must not rise) and the version-consistency check (`--mode ci`, all version sources agree, single Alembic head) |
| 1b | `scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push` | Exit 0. `--all-files` alone runs the commit-stage hooks only; this is the push tier CI runs as its second pre-commit step (frontend production build, whole-tree bandit, the whole-tree guards). The frontend build hook runs i18n parity, svelte-check, vitest with the coverage floors, the frontend test auditor and its self-test and the vite build (`guard-eslint-ratchet` lints the same tree in this stage); the `docs-build` hook runs the docs-site build |
| 1e | `scripts/engine/engine-cargo-hook.sh <arm>` for `clippy check patched test doc deny`, as three legs: `1.1e-lint` (`clippy check patched deny`), `1.1e-test` (`test`) and `1.1e-doc` (`doc`) | Exit 0 from every arm. The engine gate hooks, which leg 1b skips (`SKIP` = the workflow's `ENGINE_GATE_HOOKS`, as CI does) and engine.yml runs. The three legs start first, in the background, and are collected at the end of stage 1 (bash `wait`), so the engine compile overlaps the other legs and each other: each builds in its own cargo target dir, and the doc arm keeps one per feature leg, so a warm run re-documents only the crates that changed. The commit-stage arms (fmt, shear, kernels) stay in leg 1. `test_test_matrix_engine_leg.py` proves 1b and 1e together run every push-stage hook once |
| 2 | `scripts/test/run-backend-tests.sh --throwaway-db` | Exit 0, 0 failures. Runs the backend unit/API suite itself on a throwaway Postgres migrated with this tree's alembic, so it needs no stack. It used to re-report a saved run (`--require-fresh --summary`), which ran no test and failed when nobody had made one; `--summary` without fresh evidence now exits 5 (NOT MEASURED) |
| 6 | `./scripts/guards/validate-deployments.sh` | Every permutation `ok`, no "documented flag with no matrix entry" |
| 8 | `backend/venv/bin/python3 scripts/guards/audit-route-coverage.py --json` | Uncovered-route count not increased vs the prior run |
| 9 | `python3 scripts/security/dependency-audit.py` | Exit 0: no critical or high advisory in the locked npm, pip or cargo dependencies that is not in `security/dependency-audit-allowlist.yaml`. Exit 3 (a tool did not run, for example no network) is not a pass |
| 10 | `scripts/test/run-backend-tests.sh --throwaway-db tests/integration/test_migrations.py -m integration` | Exit 0, 0 failures, 0 skipped. Runs on a throwaway Postgres migrated with this tree's own alembic, so it needs no dev stack: fresh upgrade to head, round trip down to the last release and back, upgrade of each released schema dump. Does not prove the live dev database |
| 11 | `deploy/helm/tests/static.sh` | Exit 0. Step 1 of the chart test leg, from the pinned images of `deploy/helm/tests/tool-versions.env`, no cluster: `helm lint --strict` (Helm 3) for four values sets, `helm template` into `kubeconform -strict` at the cluster version, the schema refuses an unknown key in each `ci/` file, `ct lint`, `trivy config` with no high or critical finding, and the compose parity check. Exit 3: Docker, or Python with PyYAML, is missing. The k3d installs (`install-cpu.sh`, `install-gpu.sh`) are Scenario H of leg 3, not this leg |

Leg ids are `1.<row>`: row `1b` is leg `1.1b`, row `1e` is the three legs `1.1e-lint`, `1.1e-test` and `1.1e-doc`. Rows 3, 4, 5 and 7 are gone: each was a check a hook leg above already runs (audit-tests and version-consistency in leg 1, the frontend check and the docs build in leg 1b), so a stage-1 run executed it two or three times. `--only 1.3`, `1.4`, `1.5` or `1.7` now exits 2 and names the hook that runs the check. The G0 command of a gated round is
`scripts/test/test-matrix.sh 1 --expect-head <sha>`; step R then runs stages `2` and `3`, never `all`, which starts at stage 1 again ([the round](release-run-details.md#before-you-start)).

### The gated round: one pinned commit, one verdict file

`--expect-head <sha>` makes the run refuse to start (exit 3, no leg runs, no ledger written) when the working tree is not clean or `HEAD` is not `<sha>` (a full or abbreviated commit id). Every run that executes legs writes, beside `REPORT.md` in `.test-matrix/<timestamp>/`, a `status.tsv`: one line per leg, tab-separated `leg`, `verdict`, `commit`, `seconds`. The verdict is one of the words `REPORT.md` uses: `PASS`, `FAIL`, `SKIP` (not measured), `BLOCKED` (a precondition was not met) or `ABORT` (the operator declined). A red leg is never retried into green. A fix round reruns only the legs the fix touched, `scripts/test/test-matrix.sh --only <leg> --expect-head <new sha>`, and writes its own `status.tsv` for the new commit. A run on a dirty tree records `<sha>-dirty`. Leg `2a` reads the files: with a `1.1b PASS` row for its own clean commit it runs the gate without the frontend phase, which that hook already ran (`60-test.sh` re-checks the row).

### Reusing a pass on the same content (`--reuse`)

With `--reuse`, a stage-1 leg that already passed on the same content is not run again. The key (`scripts/pipeline/cache.py`) covers the tree (`git rev-parse HEAD^{tree}`: an amended message keeps it, any content change moves it), the leg's command and the scripts that run it, the declared environment (`SKIP`, the `OT_*` and `RELEASE_*` families) and the tool versions of the leg's fingerprint classes (`REUSABLE_LEGS` in the script). Such a leg's `status.tsv` row is `PASS` with a fifth column `reused_from=<run directory>`, and `REPORT.md` says `REUSED from <run directory>`; readers of the first three columns, such as leg `2a`'s frontend check, treat it as the pass it is.

Only a `PASS` of a clean tree is recorded: `FAIL`, `SKIP`, `BLOCKED`, `ABORT` and a harness failure run again every time, a dirty tree (untracked files included) gets no key, and a leg that changes the tree while it runs is not recorded. Leg `1.9` and every stage 2, 3 and 4 leg read state outside the tree (advisory databases, a running stack, registries, images) and always run. Records live in the main checkout's `.test-matrix/cache/v1/` (`OT_RESULT_CACHE_DIR` overrides it); `scripts/release/release-tidy.sh --yes` removes those older than 30 days whose run directory is gone.

This overlaps with, but is not identical to, what `./scripts/release/release.sh preflight <v>` and
`verify <v>` run (version consistency, the deployment matrix and the docs build are in both).
Run this stage standalone when you are **not** cutting a release; the release pipeline runs its
own gates, defined in `scripts/release/release-criteria.yaml`.

Stage 2 — Dev-mode integration: see [Test matrix: dev-mode integration (stage 2)](./test-matrix-dev.md).

Stage 3 — Deployment mode (prod): see [Test matrix: deployment mode (stage 3)](./test-matrix-prod.md).

## Test data & fixtures

What each stage actually uploads/transcribes, for developers extending this matrix or writing a
new rehearsal leg — none of it needs network access or a committed binary asset beyond what's
already in the repo:

| Stage / leg | Data source | Why |
|---|---|---|
| Stage 1, Cycle 2C | none (config/compose validation, or GPU memory check only) | no media needed |
| Cycle 2A (e2e, chat) | `backend/tests/e2e/conftest.py`'s `owned_media_factory` — uploads an ephemeral file per test, deleted in its own teardown | e2e tests must never persist changes to dev data (root `CLAUDE.md`) |
| Cycle 2A legs 3-4 (chat) | canned scenario responses from `scripts/test/mock-llm-server.py` (`mock-gpt`/`mock-echo`/`mock-error`/`mock-reasoning`), or a real `llm-test-vllm` model for leg 4 | exercises the app's actual error handling, not a stub that always succeeds |
| Cycle 2D | none — `lite-smoke.sh` is topology-only (no GPU worker, no resident GPU memory); it does not upload anything | see the "TOPOLOGY-only" warning above |
| Stage 3 fresh-install / upgrade | `scripts/release-tests/provision-test-media.sh` — derives small (under 5 MB) real-speech clips from real-speech assets **already in the repo** via `ffmpeg`, never a network fetch. Rejects the e2e suite's synthetic 440 Hz sine and `watch/podcast.mp3` (both silent-of-speech) specifically because the scenario's core assertion is "transcript is non-empty," which a tone or synthetic clip can't honestly prove | reproducible on any checkout, no decaying external URL, and the assertion means something because the source audio genuinely has speech |
| Stage 3 lite-mode | `scripts/test/mock-asr-server.py`'s canned Gladia-shaped response, reshaped from `backend/tests/fixtures/media/sample_transcript.json`, containing the distinctive token "Zylofenix" so search/citation assertions can confirm the right content actually round-tripped | no GPU, vendor API key, or network egress required for the whole `--lite` pipeline rehearsal |
| Stage 3 PKI | `scripts/ops/pki/test-certs/clients/*.p12`, generated by `scripts/ops/pki/setup-test-pki.sh` (gitignored, contains private keys — never commit) | real client-cert auth, not a stub |

If a future leg's fixture needs are **not** covered by one of the above (e.g., a rehearsal that
needs a specific language, a specific speaker count, or a specific duration), extend
`provision-test-media.sh`'s `SOURCES` list or add a new derivation step there rather than
committing a new binary fixture or reaching for a network URL — that script's header explains
the reasoning in full.

## Stage 4 — Image/release gates

**~45-90 min. Mostly already automated — this stage is "confirm existing automation covers it,"
not new work.**

```bash
./scripts/release/release.sh build <v>       # local images, every declared arch leg; non-host arches need USE_REMOTE_BUILDER=true, else 2-3h under QEMU
./scripts/release/release.sh scan <v>        # scans what build just produced
./scripts/release/release.sh publish <v> --yes
./scripts/release/release.sh promote <v> --yes
```

`scan`'s security-tooling check is a **warn**-severity preflight, not a blocking one — a missing
`trivy`, `grype`, or `syft` on `PATH` silently reduces scan coverage rather than failing the
stage. Verify all three are installed before starting Stage 4.

`scripts/test/test-matrix.sh --only 4` runs the scan for real:

```bash
scripts/release/50-scan.sh "$(tr -d '[:space:]' < VERSION)"
```

The **stage script**, not `release.sh scan`, for the same reason Stage 3 calls `65-rehearse.sh`:
`50-scan.sh` does the work, `release.sh` owns the `.release/<version>/` ledger, so the matrix can
run the gate without writing a ledger entry a real release would then read as current. The
dispatcher warns up front about any of the three scanners missing from `PATH`, so a thin scan
does not read as a thorough one. `build`/`publish`/`promote` remain `release.sh`-only: `publish` and
`promote` reach Docker Hub, and nothing outside the release pipeline should invoke them.

## Time budget

| Stage | Time |
|---|---|
| Stage 1 (legs 1.1 to 1.11; 1.1b adds the frontend production build) | 6-9 min before 1.1b, 1.9 and 1.10 were added; not re-measured |
| Cycle 2A | 90-120 min |
| Cycle 2B | 30-45 min |
| Cycle 2C | 20 min |
| Cycle 2D | 20 min |
| Stage 3 (fresh-install + upgrade) | 3-5 h |
| Stage 3 (lite-mode rehearsal) | 30-45 min |
| Stage 4 | 45-90 min (2-3 h if the remote builder is unavailable) |
| **Full matrix** | **~7-9 h — realistically one working day with triage** |

Sequencing: Stage 1 + Cycle 2A fit in one day. Cycles 2B/2C/2D plus Stage 3 fit in a second day.
Stage 4 happens naturally as part of an actual `release.sh run` — don't schedule it separately. Leg `2e` (the model matrix) is pipeline-only, not a `test-matrix.sh` row: [what it proves](./model-matrix-leg.md). So is `llm-real`: the full pipeline smoke with the LLM provider set to Anthropic (the key read by name from the owner's `.env`; no key is NOT MEASURED), on one engine card; the local-vLLM variant is the opt-in `smoke-on-built.sh llm-local`.

## Before a release: `test-matrix.sh pre-release`

`pre-release` goes **beside `release.sh run`**, never beside `test-matrix.sh all` or a stage run.
A leg is left out of it only when a release stage runs that leg's exact command: `verify` runs
legs `1.6` and `1.9`, `test` *is* leg `2a`, `rehearse` *is* leg `3` and `scan` *is* leg `4`.
`scripts/test/test-matrix.sh pre-release` runs everything else: `1.1`, `1.1b`, `1.1e-*` (hooks and
engine gates; `30-verify.sh` runs none), `1.2` (backend summary), `1.8` (route coverage), `1.10`, `1.11`,
`2b`, `2c`, `2d` and `3-pki`. `backend/tests/unit/tooling/test_test_matrix_pre_release.py` proves
the union is every leg, and that the command of each covered leg is written in the stage script
that claims it. The old `2a-overlays` and `2a-auth` legs are gone: `release.sh test` runs the whole
gate with every overlay up (so every overlay-dependent test) and the auth e2e. `--only 2a-overlays`
and `--only 2a-auth` exit 2 and say so. `OT_TEST_SHARDS=2|4` runs `2a` on several stacks, each test once ([details](release-test-shards.md)).
Here 4 fit: GPU 1 one stack, the A6000 two pinned and a third on the lazy `rtx3080ti-12g` profile.

## Anti-staleness

`scripts/test/test-matrix.sh` parses this document's leg tables and fails loudly if a documented leg
has no matching implementation in the script, or vice versa — the same technique
`scripts/guards/validate-deployments.sh` uses to keep its deployment matrix from drifting out of sync
with `opentr.sh`. Don't add a row here without adding its leg to the dispatcher in the same
change, and don't add a leg to the dispatcher without a row here.
