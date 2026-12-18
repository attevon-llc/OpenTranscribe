# Pipeline review, pass 1 (TST-6, R12)

Taken on `66bc72515` (branch `hardening/phase-2`), 2026-12-17. Read-only: no hook, workflow,
script or test changed, and no suite was run. Pass 2 runs in phase 6 on the final suite and adds
the release-round timing.

Read as one pipeline: `.pre-commit-config.yaml` (127 hooks: 94 at the commit stage, 31 at the push
stage, 2 at `commit-msg`; 13 with `always_run`), the 14 files in `.github/workflows/`,
`scripts/test-matrix.sh`, `scripts/run-dev-tests.sh`, `scripts/run-integration-tests.sh`,
`scripts/e2e/run-e2e.sh`, `scripts/lane-check.sh`, and the wave recipe that calls them
(`.claude/work/repo-hardening/schedule-v3-2026-12-17.md`, tiers 2 and 3).

Owner direction: the speed-up (TST-5 session 2) runs after all coding, on the final suite. Every
row below is input for that session, for XL-5 (hook and workflow convergence) or for the
coordinator's wave recipe. Nothing here is to be changed before then.

## Official pages the findings rest on

- pre-commit, [stages](https://pre-commit.com/#confining-hooks-to-run-at-certain-stages): a hook
  runs in the stages of its own `stages`; if the config gives none, the hook repository's manifest
  value applies, and `default_stages` applies only when neither is set. `pre-commit run` without
  `--hook-stage` runs the `pre-commit` stage only.
- pre-commit, [`run` options](https://pre-commit.com/#pre-commit-run): `--verbose` prints every
  hook's id and duration; without it only hooks that print output show a duration.
- pre-commit, [`SKIP`](https://pre-commit.com/#temporarily-disabling-hooks) and
  [hook keys](https://pre-commit.com/#hooks-always_run) (`always_run`, `pass_filenames`, `files`).
- GitHub Actions, [`timeout-minutes`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_idtimeout-minutes):
  the default is 360 minutes.
- GitHub Actions, [skipped required checks](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/troubleshooting-required-status-checks#handling-skipped-but-required-checks):
  a workflow skipped by a workflow-level `paths` filter leaves its required check pending; a job
  skipped by a job-level `if` reports success.
- GitHub Actions, [`concurrency`](https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#concurrency)
  and [dependency caching](https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/caching-dependencies-to-speed-up-workflows).

## Measured times used here

| What | Time | Source |
|---|---|---|
| Unit and API suite, 40,309 tests, in the gate container | 44 min (also 20 min and 38 min on other runs) | full wave run 3; `schedule-v3` tier 2 |
| Live-stack integration phase, 574 tests, serial | 39 min | full wave run 3 |
| e2e: parallel phase 29 min, chat 18 min, visual 4 min | 51 min | full wave run 3 |
| Leg 1.1, commit-stage hooks on all files | 465 s, 592 s, 803 s | `.test-matrix/*/status.tsv` |
| Leg 1.1b, push-stage hooks on all files | 2,317 s to 2,960 s (39 to 49 min) | same |
| Inside 1.1b: `eslint-typed` 358 s, `frontend-build` 311 s, `guard-eslint-ratchet` 76 s, `guard-knip` 12 s, `docs-build` 8 s, five more under 6 s | 776 s in total | `.test-matrix/20261217T230007Z/1.1b.log` |
| Legs 1.6, 1.8, 1.9, 1.10 | 21 to 27 s, 39 to 80 s, 20 to 31 s, 52 to 54 s | `status.tsv` |
| CI, both hook legs side by side | about 8 to 9 min and 7 to 8 min | comment at `pre-commit.yml:70-74` |

**Not measured in this pass: the time of each hook.** Timing every hook means running both stages
on all files with `--verbose`, which a lane may not do. Row N1 gives that job to the next wave.

## Phase-0 review items: what FX-0l fixed and what remains

Source: `.claude/work/repo-hardening/phase-0-review-2026-12-17.md`, "Pipeline as a whole".

| Item | State now | Evidence | Lane |
|---|---|---|---|
| `guard-suppressions` walked the whole tree on every commit (20 s) | Fixed | Two hooks: staged files at the commit stage, whole tree (`pass_filenames: false`) at the push stage | none |
| `guard-naming-leaks` walked the whole tree on every commit (5 s) | Fixed | Same split | none |
| Five `guard-*-layout` hooks, `check-tier-matrix`, `check-parity-ledger`: seven `always_run` start-ups | Remains, about 1 s per commit | `.pre-commit-config.yaml`, 7 hooks with `always_run` at the commit stage | Keep, because each prints its own name on failure and the cost is about 1 s. XL-5 may merge the five layout hooks into one if it touches them anyway |
| CI ran naming-leaks twice per PR | Fixed | `SEAM_GUARD_HOOKS` skipped in both legs, `pre-commit.yml:59-63` | none |
| Commit-stage `gitleaks` passed with nothing to scan in CI | Fixed | `VACUOUS_COMMIT_HOOKS`, `pre-commit.yml:53-58`; the push-stage tree scan is the real one | none |
| `check-parity-ledger` passed with nothing to compare in CI | Fixed | Same list; the merge-base step is the real check | none |
| Leg 1.1b repeated legs 1.3, 1.4, 1.5 and 1.7 | Fixed | Legs removed, `test-matrix.sh:131-133` and `REMOVED_LEGS`; leg 1.1 skips the superseded commit hooks | none |
| Leg 2a repeats the frontend checks | **Remains** | `run-dev-tests.sh:661-662` runs `frontend-check.sh --check-only` (eslint, svelte-check, the whole vitest suite, audits) after 1.1b's `frontend-build` and `guard-eslint-ratchet` ran the same on the same commit | TST-5 s2: leg 2a passes a flag that drops the frontend phase when 1.1b is green on the commit (about 4 to 5 min) |
| The migration tests run twice | **Remains** | Leg 1.10 runs `tests/integration/test_migrations.py` on a throwaway database; gate phase 3 selects all of `tests/integration/` and does not exclude it (`run-integration-tests.sh:760-763`) | TST-5 s2: keep leg 1.10 (it needs no stack) and deselect the file in phase 3, or the reverse; about 1 min |
| The golden path runs twice | **Remains** | The marker is not opt-in (`backend/tests/e2e/pytest.ini:74`), so the full e2e phase 1 runs it, and the recipe runs `run-e2e.sh -m golden_path` again | Coordinator recipe: in a full wave keep only the planted-red run as a separate step |
| The unit suite runs twice on a wave commit | **Remains, by recipe** | Fast-wave leg U (host venv, throwaway Postgres) and gate phase 1 (stack image, live MinIO and OpenSearch) both run the 40,309 tests | Coordinator recipe: a commit that gets a full wave skips fast-wave leg U; leg 1.2 then reads the gate's artifact. Saves 20 to 44 min per full wave |
| Stack recreated up to three times in one run | Fixed | One `setup_overlays` call with the union of flags, `run-dev-tests.sh:552-559` | none |
| No unbounded waits | Still true | The only poll loop in the five scripts and their overlay library is `wait_for_lldap_ready`, bounded at 60 s (`scripts/lib/dev-test-overlays.sh:395-402`) | none |

## New findings

| Id | Where | Finding and evidence | Fix | Lane |
|---|---|---|---|---|
| N1 | Legs 1.1 and 1.1b | 72% of the push leg has no owner. The log holds 10 durations that add up to 776 s of 2,808 s; pre-commit prints a duration only for a hook that prints output. The other 2,032 s sit in about 20 silent hooks (candidates: the four engine cargo hooks, `guard-hidden-mypy`, recursive `bandit`, `guard-deptry`, the gitleaks tree scan, `guard-duplicates`). Leg 1.1 has no per-hook time at all | Run both legs once with `--verbose` in the next wave and file the table here. No decision about a slow hook before that | TST-5 s2 (first step) |
| N2 | Commit stage | The two-minute rule cannot be checked yet. Commit hooks that run cargo or a suite when their files change: `engine-clippy`, `engine-kernels`, `engine-spikes-clippy`, `engine-spikes-test`, `engine-spikes-doc`, `whisper-native-clippy`, `whisper-native-test`, `frontend-check`, `mypy` | With the N1 table: any hook over about two minutes moves to the push stage (as `engine-test` already did), never out of the gate | TST-5 s2 measures, XL-5 moves |
| N3 | Push leg, local only | Leg 1.1b takes 39 to 49 min here and 7 to 8 min in CI. CI skips the eight engine hooks (`ENGINE_GATE_HOOKS`, they run in `engine.yml`); locally they build into `<checkout>/.claude/tmp/cargo-target/hooks` (`scripts/engine-cargo-hook.sh:69`), so each wave worktree compiles the engine from cold | Confirm with N1. Then give the wave worktree one kept target directory, cleaned when the wave ends | TST-5 s2 |
| N4 | Both stages | Six upstream hooks run in both stages: `trailing-whitespace`, `end-of-file-fixer`, `check-added-large-files`, the two shebang checks and `shfmt` appear in the push-leg log (`1.1b.log:2-6,501`). Their repositories' manifests name `pre-push`, and `default_stages` does not override a manifest. Seconds, but two of them rewrite files during a push run | Give each `stages: [pre-commit]` | XL-5 |
| N5 | 8 workflows | Fifteen jobs have no `timeout-minutes`, so a hung job holds a runner for six hours: `pre-commit-stage` (both legs), `pre-commit`, `changes`, `frontend-tests`, `engine.yml` `gates`, `seam-guard.yml`, `deploy-docs.yml` (2), `release-validate.yml` (4), `docs-live-check.yml` `alert`, `label-from-template.yml`, `docker-publish.yml` `refuse` | Set a limit of about three times the measured run on each | XL-5 |
| N6 | `pre-commit.yml` | The test auditor and its self-test run twice per backend PR: as hooks `audit-tests` and `audit-tests-selftest` in the commit leg (`--all-files`), and as two steps of shard 1 | Delete the two shard steps; the hook leg is a required check | XL-5 |
| N7 | `pre-commit.yml` | Both hook legs install the spike Rust toolchain, `cargo-deny` and `cargo-shear`, and the commit leg runs the `engine-spikes-*` and `whisper-native-*` cargo hooks on every PR. The job caches hook environments and mypy but no cargo registry or target directory (`engine.yml` caches both) | Gate these hooks on a `spikes` path filter, the way `FRONTEND_ONLY_HOOKS` is gated; add the cargo cache for PRs that do touch them | XL-5 |
| N8 | `pre-commit.yml`, push leg | `docs-build` runs on every PR, including backend-only ones, and installs `docs-site` dependencies inside the hook with no cache (`scripts/docs-build.sh`, case 4; the Node set-up action caches the frontend lock file only) | Gate it on a docs path filter and cache `docs-site/package-lock.json` | XL-5 |
| N9 | `scripts/docs-build.sh` | In a linked worktree with no shared `node_modules` the hook prints a message and exits 0, so a wave leg run from a worktree can report the docs build green without building. The run of 2026-12-17 23:00 did build (`1.1b.log:30-38`) | In an all-files run, exit with the "not measured" code instead of 0 | TST-5 s2 (its "harness failed" exit-code step) |
| N10 | Gate phase 3 | 574 tests in 39 min with no `-n`. Parallel over the whole selection was tried and rejected (`run-integration-tests.sh:614-645`); the self-contained files already run beside it with `-n 4` | From `integration.xml`, list the slowest files and move every file that owns its data into the self-contained lane | TST-5 s2 |
| N11 | Gate phase 1 | The same suite took 20, 38 and 44 min on one day. The spread points at host load (other legs running beside it) more than at the suite | Record the load average and the worker count in the phase header so runs can be compared; then the collection work of TST-5 step 3 | TST-5 s2 |
| N12 | `run-e2e.sh` chat phase | About 35 chat tests take 18 min, serial, a third of the e2e time | Measure per test from `e2e-chat.xml`; group by the mock scenario so files that share none can run side by side | TST-5 s2 |
| N13 | Fast-wave recipe, leg G | `lane-check.sh` (35 hook-backed guards) runs, and then leg 1.1 and the push-stage run execute the same hooks on the same commit | Drop `lane-check.sh` from the fast wave; it stays the lane's own check | Coordinator recipe |
| N14 | `deploy-docs.yml` | The concurrency group and the `deploy` condition test for `pull_request`, an event the workflow does not listen to | Delete the dead branches | XL-5 |

## Recorded keeps

| What | Keep, because |
|---|---|
| Leg 1.2 runs no tests (`--require-fresh --summary`) | It re-reports the run of the same commit and refuses any other (`run-backend-tests.sh:132-165`). Running the suite inside the leg would be the second run this review is removing |
| Gate phase 2, the security suites again under `FIPS_MODE=true`, and the CI job of the same name | The only run with FIPS on; the FIPS-off pass was already deleted as a duplicate |
| Gate phase 5b (session-lifetime audit) beside the hook of the same name | Static, seconds, and the gate also runs outside a wave where no all-files hook run precedes it |
| Whole-suite collection in three places (fast-wave `ids.txt`, gate phase 6 twice in parallel, CI `backend-shard-proof`) | Each proves a different thing (ids against the ledger, determinism between processes, shards cover every test once); about 40 s each |
| Eight CI shards, each installing the full requirements | Sharding is measured (issue #1099) and pip is cached; pass 2 reads the install time from a real run before judging it |
| `scripts/dependency-audit.py` in `dependency-audit.yml` (per PR), `security-scan.yml` (weekly) and leg 1.9 | Advisories change with the date, not with the code |
| `release-validate.yml` `schema` job repeats three structural tests the shards run | Its point is the tag push and the daily run; on a PR it fires only when a version file changes |
| Workflow-level `paths` on `engine.yml`, `release-validate.yml`, `deploy-docs.yml` | Correct as long as none of their checks is made required (a skipped workflow leaves a required check pending). `pre-commit.yml` uses a `changes` job instead, which is why its checks can be required |
| `seam-guard.yml` without a concurrency group | One script, a few seconds |
| The `pre-commit` and `frontend-tests` jobs that only read another job's result | They are the stable names branch protection requires |
| One stack per `run-dev-tests.sh` run; e2e phases with one Playwright output folder each | Already the right shape |

## For pass 2 (phase 6)

1. The per-hook table from N1, and the two-minute decisions of N2.
2. Each row above: fixed, or still open with its lane.
3. The release round timed from the rehearsal's own records (Scenario A three times, Scenario B
   in two variants, Scenario H) with the total for the owner. Not looked at in pass 1.
4. CI job times from a real run of the final tree (`gh run view --json jobs`); the last runs on the
   remote are from 2026-12-06 and predate this branch.
