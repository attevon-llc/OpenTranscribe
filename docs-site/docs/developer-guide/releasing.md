---
sidebar_position: 7
title: Releasing
description: How an OpenTranscribe release is cut, gated, and published — the staged orchestrator, the criteria file, and the four rehearsal scenarios.
---

# Releasing

A release is a set of **independently runnable, skippable, resumable stages**
driven by `scripts/release.sh`. Nothing here is a checklist you follow by hand;
the mechanics are code, and the gates fail loudly.

:::info[Why it works this way]
The process used to be three markdown checklists that disagreed with each other.
The most recent release proved the cost: one of them documented "append a row to
`expected-schemas.tsv`", nothing enforced it, and the row was silently skipped —
so the file that called itself "the single source of truth for the schema version
of each release" was wrong and no one noticed for four months.

Every rule below is either **derived at run time** or **enforced by a check**.
Nothing depends on remembering. The same failure shape recurred once more
(issue #783): `FROM_VERSIONS` was documented as running the upgrade scenario
once per source, and did nothing — assigned into a variable, read by no loop.
It is now the derivation described under [The rehearsal scenarios](#the-rehearsal-scenarios)
below, guarded by a test that fails on any documented knob nothing reads.
:::

## The command

```bash
./scripts/release.sh status              # where am I?
./scripts/release.sh reset 0.5.0         # clear the ledger before a real run
./scripts/release.sh explain publish     # what does this stage do, and is it reversible?
./scripts/release.sh preflight           # seconds — fails fast on the usual suspects
./scripts/release.sh run 0.5.0 --yes     # the whole sequence (without --yes it stops at `tag`, exit 4)
```

Useful flags on `run`:

| Flag | Effect |
|---|---|
| `--skip scan,rehearse` | Turn stages off |
| `--only build,scan` | Run just these |
| `--from build` | Resume mid-flight |
| `--dry-run` | Print every command, execute nothing |
| `--json` | Machine-readable criteria + an explicit `next[]` |
| `--yes` | Required for `tag`, `publish`, `promote` and `finish`; also approves `rehearse` and `smoke` stopping and restarting the live stack |
| `--serial` | `run` only: keep the strictly ordered schedule (also `RELEASE_SERIAL=1`). Default: `test` runs beside `build` then `scan` when all are selected |
| `--host-arch-only` | Build, scan and rehearse only the host-architecture (linux/amd64) legs (also `RELEASE_HOST_ARCH_ONLY=1`). See "Host-arch-only builds" below |
| `--patch` | Verify the version delta is a patch and, if the diff allows, waive the rehearsal scenarios — see [Cutting a patch release](#cutting-a-patch-release) |

State lives in `.release/<version>/steps/` (gitignored) and records status,
operator, git SHA, when the stage started, how long it took (`started=`, `duration_s=`),
and any override — so a release that dies at hour three
resumes rather than restarting.

**Start a real run from a clean ledger.** After rehearsals the table accumulates
history — stages that failed for reasons since fixed, stages recorded before they
were implemented, stages still `pending` whose work was done by hand. `reset`
clears `.release/<version>/` and nothing else: no artifact, image, or tag is
touched. It prints what it will clear and asks first.

### Driving it from a script or an agent

Exit codes are stable, so nothing has to parse prose to know what happened:

| Code | Meaning | What to do |
|---|---|---|
| `0` | Stage passed | Continue |
| `1` | A **gate failed** | Fix the finding and re-run, or `--force-<stage> "reason"` |
| `2` | **Misuse** — bad arguments | Fix the invocation; retrying verbatim won't help |
| `3` | **Precondition unmet** — live stack up, builder unreachable, dirty tree | Resolve the precondition; this is *not* a gate failure |
| `4` | **Operator aborted** — a declined prompt, or an external stage run without `--yes` | Nothing ran; re-run when ready |

The `1` / `3` split is the one that matters: a `3` means the release was never
evaluated, so treating it as "the release is bad" is wrong.

Add `--json` to any stage for a machine-readable result. Logs go to **stderr**
and JSON to **stdout**, so they never interleave:

```bash
./scripts/release.sh verify 0.5.0 --json | jq -e '.status'
```

```json
{"stage":"scan","version":"v0.5.0","status":"fail",
 "criteria":[{"id":"no-critical-cves","status":"fail","actual":22,"expected":0}],
 "next":["--force-scan \"reason\"","fix the findings and re-run"]}
```

`next[]` enumerates the **legal moves** from that state — it exists so an agent
recovers with a supported action instead of inventing one.

`./scripts/release.sh status --json` returns the whole ledger, which is the
resume point for an agent that lost its context.

### Overriding a gate

A gate can be overridden, never silently:

```bash
./scripts/release.sh scan 0.5.0 --force-scan "why this is acceptable"
```

The reason is **mandatory** — there is deliberately no bare `--force`, because an
override with no recorded justification is the thing the mechanism exists to
prevent. The stage is recorded as `overridden` with the operator and the reason,
not as a pass, and it surfaces in the readiness report. The Fortune-100 posture
is not "no exceptions"; it is "no *undocumented* exceptions".

`--force-<stage>` works for any stage, and an unknown stage name is rejected
rather than silently ignored.

## Host-arch-only builds

When the remote arm64 builder is slow or unreachable, `./scripts/release.sh run X.Y.Z --host-arch-only`
(or `RELEASE_HOST_ARCH_ONLY=1`) builds, scans and rehearses only the legs for the host architecture so
the release test and rehearsal can run on the Linux images. It is a recorded exception, never a pass:
`preflight`'s `remote-builder`, `build`'s `every-declared-leg-built`, `scan`'s `every-arch-leg-scanned`
and `rehearse`'s `arm64-web-legs-run` record `not-measured` with a waiver (warn), and `build` writes
`.release/<version>/host-arch-only`. `publish` and `promote` refuse (exit 3) while that file exists.
Re-run `build` without the flag (it removes the file) to build every leg before publishing.

## Stages

| Stage | Does | Leaves this machine? |
|---|---|---|
| `preflight` | Version agreement, clean worktree, remote ARM64 builder reachable, scanners present, `HUGGINGFACE_TOKEN`, model fixtures, disk, deployment matrix, CHANGELOG section (early notice), live-stack state (informational) | no |
| `bump` | Writes all five version sources, promotes `[Unreleased]`, refreshes the committed roadmap snapshot, re-verifies, then commits `chore(release): bump version to X.Y.Z` | no |
| `verify` | Fast gate: consistency, deployment matrix, manifest, structural tests, docs build, visual-baseline freshness | no |
| `test` | `run-dev-tests.sh --backend-only --e2e-smoke --export-capability` (the integration gate plus the smoke E2E subset) on its **own isolated `--fresh` stack**, started once with the union of the overlays both `run-dev-tests.sh` calls need (asked via `--print-overlay-flags`, so neither call recreates the app tier) (name `rel-<version>`, port offset 400, NAS overlay never loaded, destroyed before and after; the dev stack is neither needed nor touched). Override with `RELEASE_TEST_FRESH_NAME`, `RELEASE_TEST_PORT_OFFSET`; `RELEASE_TEST_KEEP=1` keeps it for diagnosis. A **preflight** runs before the build and again once the stack is healthy and exits 3 with the reason if: another `release.sh`/`run-dev-tests.sh`/`run-integration-tests.sh` or another `otfresh-*` stack is running; a scratch OpenSearch index takes over `RELEASE_TEST_OS_MAX_SECONDS` (5) to create and delete, or any cluster/index block is set; the data volumes are not tmpfs; or 1-min load is not below `RELEASE_TEST_MAX_LOAD` (40). It clears nothing. It also records the service images it tested and a fingerprint of the tested backend (`tested-images.tsv`, `tested-fingerprint.txt`; criterion `tested-images-recorded`) | no |
| `build` | Local images with the version build-args — **pushes nothing**. Opt-in `OT_BUILD_HOST_CONCURRENT=true` (default off, `OT_BUILD_HOST_JOBS`, default 2) builds the host-arch legs concurrently with per-leg logs replayed in order; every leg must still pass | no |
| `scan` | Reports are staged in the gitignored `.release/<version>/scan-reports/` (override `OT_SCAN_DIR`), so a scan never dirties tracked files; only `finish` copies the publishable set into `security-reports/`. Trivy/Grype against the **locally built** images, plus `scripts/check-image-hygiene.sh` on every per-leg tag (`images-carry-no-dev-artifacts`: a leaked `mutants/`, test DB, cache, key or `.env` fails; an image it cannot inspect is `not-measured`). Vulnerability DBs are fetched once and pinned for every leg (`trivy image --download-db-only`, `grype db update`; `SCAN_DB_UPDATE=false` uses the DB on disk), and both DB versions are recorded in each `*-scan-verdict.json`. Components scan as background jobs (`SCAN_JOBS`, default 3, Trivy on `--cache-backend memory` while concurrent); inside a leg Trivy starts beside syft and only Grype waits for the SBOM. Every tool logs a `[scan-time]` start and end line per tool per leg | no |
| `rehearse` | Cold-cache model download, then fresh-install, upgrade and lite-mode scenarios; **needs the live stack stopped** (it can stop and restore it for you, with approval) | no |
| `tag` | Refuses unless the ledger's `test`/`build`/`scan`/`rehearse` steps are `done` or `overridden` **at HEAD, or at an ancestor with only evidence-neutral paths changed since** (`artifacts-match-tagged-commit`; the per-stage neutral set is `evidence_neutral_paths` in `release-criteria.yaml`: CHANGELOG, `docs/**` and root `*.md` for all four, plus `docs-site/**` and `.release/**` for `test`/`rehearse` only because the docs image bakes `docs-site/` in; every stale stage named; `--force-tag "reason"` overrides). A commit that touched only `backend/tests/**` on top of those keeps `build`/`scan`/`rehearse` evidence only when every leg's local image ID still equals the one `build` recorded (`legs.tsv`) and `scripts/release-tests/**` is byte-identical; the reuse is written to `steps/<stage>.reuse` and `test` always re-runs. Then `shipped-python-equals-tested`: the host-arch backend leg's `pip freeze --all` and `/app` files (the git-tracked files `backend/.dockerignore` lets in) must equal the tested fingerprint, else exit 1 naming the first differing path (`steps/tag.parity`; missing record = not measured). Then annotated tag + push; cuts `release/<major>.<minor>` from the tag, or on a patch fast-forwards it to the tag (plain push, never forced; a branch that has diverged is refused with exit 1) | **yes** |
| `publish` | Pushes the **already-built** legs (`docker push`, no rebuild, no re-scan) and assembles the `:vX.Y.Z` indexes; `:vX.Y.Z` only. Refuses before any push (exit 3) unless it can [sign](#signing-the-published-images); then signs each index by digest and attaches each leg's SBOM as an attestation | **yes** |
| `smoke` | Install from Docker Hub; first `cosign verify` every published index against the committed public key; verify each image's capability (CUDA vs CPU) and architecture; **needs the live stack stopped** (stops and restores it with the same approval as `rehearse`) | no |
| `promote` | Move `:latest` **by digest** — refuses to move it backwards on a backport, or onto an index that does not verify; then verifies `:latest` | **yes** |
| `finish` | GitHub release + assets | **yes** |

### Ordering rules that must not be reordered

- **`build` → `scan` → `rehearse` → `publish`.** The bytes that reach Docker
  Hub are the bytes `build` produced and `scan`/`rehearse` validated: `build`
  records every leg's local image ID in `.release/<v>/legs.tsv`, and `publish`
  refuses (exit 1, naming the leg, before any push) when a leg's ID no longer
  matches, then pushes the local leg tags with `docker push` and assembles each
  `vX.Y.Z` index from the pushed digests with `imagetools create`. It never
  rebuilds and never re-scans. `:latest` moves only in `promote`, by digest.
  Rebuilding after `scan`/`rehearse` therefore needs a fresh `scan`/`rehearse`
  before `publish` (the ledger records the new IDs, so publish itself would
  not catch a rebuild that was never re-validated).
- **`tag` before `publish`**, so CI validates the metadata while the 13.8 GB
  build runs.
- **`promote` and `finish` last.** The GitHub Release is what the installer
  resolves for "latest". There must never be a window where `releases/latest`
  names a version whose images do not exist yet.
- **`:latest` moves by `docker buildx imagetools create`**, a manifest copy — so
  `:latest` and `:vX.Y.Z` are provably the same bytes, not two builds that happen
  to share a source tree.
- **The release branch is cut at `tag`, from the tag it just pushed — never from
  `master`.** `70-tag.sh` derives `release/<major>.<minor>` from the version
  (`v0.5.1` → `release/0.5`) after the tag exists, then asserts the tag is an
  ancestor of `origin/release/<major>.<minor>` — asking origin, not the local
  ref, because that is what a hotfix operator will clone. On a
  patch the branch already exists, so a tag cut from somewhere other than
  this branch fails right here; on the first cut of a minor the branch is
  created from the tag, so the ancestry check holds by construction.
- **`promote` refuses to move `:latest` backwards.** It resolves the newest
  published release from git tags × Docker Hub before touching anything; if the
  version being promoted is OLDER than that, the copy is skipped and `:latest`
  is left alone — a pass, not a failure. See
  [Cutting a patch release](#cutting-a-patch-release).

## How `run` schedules the stages

`run` executes the selected stages in order, with one overlap: when `test` and `build` are both selected,
`test` (its own fresh stack, GPU 1) runs in the background beside `build` then `scan`. The stage scripts and
their arguments are unchanged; only the schedule is. Output of the background `test` goes to
`.release/<version>/logs/test.log` (`test.json` with `--json`). Both branches always finish and every
failure is reported, not only the first; `rehearse` and the later stages start only after both. `--serial`
restores the old order. With `rehearse` selected, Scenario D (the cold-cache model download) starts right
after `build`, beside `scan` (`65-rehearse.sh --cold-cache-only`, log in `cold-cache.log`); `rehearse`
reuses that evidence only when the recorded backend image ID equals the current image's and the oracle
passes all three D criteria, and otherwise runs D itself.

**One dev-stack stop for `rehearse` through `smoke`.** When both are selected, `run` sets
`RELEASE_DEFER_STACK_RESTORE=1`: `rehearse` stops the dev stack (with `--yes` or
`RELEASE_AUTO_STOP_STACK=true`), leaves it down, and records
`.release/<version>/stack-stopped-by-release`; `smoke` uses the same approval rule (it no longer only
refuses) and restarts the stack when it ends. If the run stops early, release.sh's exit path restores the
stack when that marker exists. A stack you stopped by hand has no marker and is never started by the
release. Opt out with `RELEASE_DEFER_STACK_RESTORE=0`. The shared logic is
`scripts/release/live-stack-lib.sh`.

**The final wave gate is `release.sh test`.** For a release candidate the wave's backend phase is
`./scripts/release.sh test <version>` run in the checkout the release is cut from, not a separate
`run-integration-tests.sh` pass: the release test's flags are a superset of the wave's, so running it once
covers both. Then `./scripts/release.sh run <version> --from build`; `tag` accepts a `test` entry at HEAD or
at an ancestor with only evidence-neutral changes since.

**What `test` does and does not cover.** `test` exercises the dev images (bind-mounted source), not the
release images. Only `rehearse` runs the release images, with a feature subset, and only `smoke` runs what
was pulled from Docker Hub (amd64 install; the lite arm64 probe runs over the remote context).
`rehearse` also runs `nginx -t` in the frontend and docs arm64 legs on the arm64 host before anything is
pushed (criterion `arm64-web-legs-run`, blocking: with no reachable `remote-arm64` context it fails with a clear message and the recorded way past it is `--force-rehearse "reason"`).

## Running the test stage

The `test` stage runs the dev gate against its own isolated `--fresh` stack, never the dev stack or the NAS
data, so its verdict does not depend on what a long-lived database happens to hold. The flow, the
preflight, the parallelism rule (`test` may run beside `build` then `scan`), detached runs, waivers and the
evidence-neutral rules are in the release skill, `.claude/skills/release/SKILL.md` ("Running the stages");
this page keeps the explanations. Closing a release (git, docker, scratch, records, milestone) is the skill's
"Closing the release" checklist; its mechanical half is `scripts/release-tidy.sh`, which lists by default and acts only with `--yes`, delegating every deletion to `git branch -d`, `./opentr.sh fresh-destroy` (`rel-*` stacks only) and `./opentr.sh test-cleanup`.

### Lessons learned (v0.6.1)

- **NAS-backed docker volumes make OpenSearch slow.** Here the docker root is network storage; a named
  volume's fsync took seconds and OpenSearch answered 503 `process_cluster_event_timeout_exception` on every
  create-index. The test stack keeps OpenSearch and Postgres data on tmpfs.
- **The tmpfs must exceed the compose disk watermarks.** `docker-compose.yml` uses absolute free-space
  watermarks (low 30 GB, high 20 GB, flood 10 GB); a smaller volume made OpenSearch block index creation
  cluster-wide at boot (`index_create_block_exception`). A test pins the size above the watermark.
- **A fresh admin gets the first-run setup wizard.** Its modal backdrop intercepts every click, so browser
  tests timed out. The stage completes it once through the same endpoint the UI uses. No browser test
  exercises the wizard's terms step; only its component test does.
- **Mock ports versus the opentr offset.** `opentr.sh` treats an exported `<NAME>_PORT` as a base and
  offsets it again, so resolved mock ports travel as `OT_RESOLVED_MOCK_*_PORT`, and the container-side port
  (what the backend reaches) never follows the host offset.
- **Warm the frontend before browser tests.** A cold Vite dev server compiles each route on first request;
  three parallel browsers hit "500 / Internal Error" on different pages each run. `warm_frontend.py` visits
  every discovered route once.
- **Rehearsal premises must be derived.** A check seeding data for a migration that the FROM release already
  shipped (v448 in 0.6.0) failed for a reason unrelated to the product. Such checks are now `N/A` by rule.

## Cutting a patch release

Entry condition: the release must be **revertible by pulling the previous
image** — the same rule [the roadmap states for what belongs in a
patch](roadmap.md#between-the-themed-releases-patch-releases), linked here
rather than restated, because a duplicated "what goes in a patch" list is
exactly the kind of table that rotted before (`expected-schemas.tsv`). If
reverting needs a migration, a data fix, or a config change, it was never a
patch.

**The branch.** `release/<major>.<minor>` is cut from the **tag**, by
`70-tag.sh`, the first time a minor ships — never from `master`. It is now
covered by the same CI as `master` (pre-commit, seam-guard, and
`release-validate.yml` all trigger on `release/**`), and by a GitHub ruleset
that blocks force-push, deletion, and direct pushes without a PR.

**The procedure**, verbatim:

```bash
git switch release/0.5
git switch -c hotfix/NNN-short-description
git cherry-pick -x <sha-from-master>
gh pr create --base release/0.5
# ... review, merge ...
git switch release/0.5 && git pull
./scripts/release.sh run 0.5.1 --patch
```

**What `--patch` does.** It VERIFIES a claim, it does not declare one — there is
no flag anywhere that says "this is a patch" (see [Version facts are derived,
never recorded](#version-facts-are-derived-never-recorded)). `release.sh`
resolves the version delta against the highest git tag strictly below the
target:

- If that delta is not a patch (minor, major, or no base tag at all), `--patch`
  is **misuse** — exit 2. Nothing about the release was evaluated, so this is a
  wrong invocation, not a gate that ran and failed.
- If it IS a patch, the diff since the base tag is checked against a widened
  trigger set — an Alembic migration, a `Dockerfile`, a dependency-lock file, a
  `docker-compose*.yml`, or either installer script. Touching any of them means
  the rehearsal runs in full, exactly as without `--patch`. Touching none of
  them means `rehearse`'s four scenarios are WAIVED, recorded in the ledger as
  `status=done detail=patch-rehearsal-waived: <reason>` — a stable, greppable
  prefix distinguishable from `--skip` (`status=skipped`) and
  `--force-rehearse` (`status=overridden`). An empty diff against the base tag
  is treated as a derivation failure, not "nothing changed", and refuses to
  waive.

**`:latest` and backports.** If the version being promoted is older than the
newest already-published release — a hotfix landing after a newer minor has
shipped — `promote` leaves `:latest` alone. That is asserted as a pass, not
skipped as a non-check: moving `:latest` backwards would silently downgrade
every existing user on their next pull.

**The back-merge.** After the release, `release/<major>.<minor>` must be merged
back into `master` so the hotfix isn't lost the next time that branch is
touched. ⚠️ **This step has no gate today** — it is the part of the procedure
most likely to be forgotten, and is flagged here as a known gap rather than a
solved one. A scheduled workflow that fails when a `release/*` branch has
commits unreachable from `master` would close it; none exists yet.

## Criteria live in one file

`scripts/release/release-criteria.yaml` declares every gate: id, command,
severity, and which environments enforce it. The local orchestrator and CI read
the **same file**, so "meets the criteria" means one thing and changing it is a
reviewable diff rather than an edit in three scripts.

A gate can be overridden with `--force-<stage>`, which requires a reason and
records it plus the operator in the ledger. Use it for a real decision — an
accepted CVE with no reachable path — never to turn a red run green.

## The rehearsal scenarios

Four scenarios run in order under `rehearse`: **D** the model downloader from a cold cache
(`test-cold-model-download.sh`), then **A** fresh install, **B** upgrade from the previous
published release(s), and **C** the lite (CPU-only, mocked cloud ASR and LLM) deployment
(`test-lite-mode.sh`). A and B rehearse the same `./opentranscribe.sh` path a real operator
runs; see [Upgrading](../operations/upgrading.md) for the operator-facing failure-recovery
guidance this rehearsal is meant to keep accurate.

```bash
./scripts/release-tests/test-cold-model-download.sh   # D: no stack needed, binds nothing
./opentr.sh stop            # required for A-C — see below
./scripts/release-tests/test-fresh-install.sh
./scripts/release-tests/test-upgrade.sh
./scripts/release-tests/test-lite-mode.sh
```

### Scenario C's demo leg (`lite-demo-overlay`)

After its feature checks, Scenario C starts the public-demo overlay (`docker-compose.demo.yml`,
layered last) on the lite stack's own images: `up -d --no-build --pull never`, so nothing is
rebuilt or pulled. It asserts the frontend and backend are healthy, `/api/health` is 200 through
the frontend, and a write is refused with `demo_read_only`. This is its own blocking criterion,
`lite-demo-overlay`, so a red demo names itself instead of failing `lite-mode`. It proves what no
other step does, that the overlay starts and serves on shipped bytes: the static
`test_nginx_upstreams_exist_in_every_mode.py` reads configs, and only a start caught the demo
frontend crash-looping on a Flower upstream scaled to 0. A run that wrote no verdict is
`not-measured`, never a pass.

### Scenario D: the downloader from an empty cache

v0.6.0 shipped a `scripts/download-models.py` whose `pyannote` group exits 1 from an empty cache
on every host, CPU and GPU alike: its warm-up transcribes synthetic sine-wave audio, VAD finds no
speech, and transformers 5.10.4 indexes an empty batch (`IndexError: list index out of range`).
A, B and C all passed, for two independent reasons. They install with
`OPENTRANSCRIBE_UNATTENDED=1`, and `setup-opentranscribe.sh`'s `download_ai_models` returns at
its first line under that flag; and each then seeds its model cache from a warm shared copy, so
even the app's lazy download never runs. The one command an interactive installer runs straight
after install had never executed under any gate.

Scenario D runs it the way an installed user gets it: the image under test
(`davidamacey/opentranscribe-backend:<VERSION>`, provenance checked exactly as Scenario A checks
it) with this checkout's `scripts/download-models.py` mounted, the same mounts as
`download-models.sh` (a unit test keeps them equal), **CPU-only** (no `--gpus`,
`NVIDIA_VISIBLE_DEVICES=void`, and the container must report `torch.cuda.is_available() ==
False`), against one empty cache. Each `--only` group runs in its own container so a failure
names its group; the group list is read from the script's own `DOWNLOAD_GROUPS`, never listed.

| Criterion | Passes when |
|---|---|
| `cold-cache-model-download` | every group exits 0 |
| `cold-cache-weights-present` | an independent check of the cache finds each group's weights (the downloader reports `partial` and `skipped` as success, so exit codes alone are not enough) |
| `cold-cache-nltk-hardlinks-fail-loudly` | the nltk group, run on a `cp -al` copy of what it produced, either fails naming nltk's pathsec refusal or exits 0 leaving a corpus nltk opens |

A subset run (`OT_COLD_CACHE_GROUPS`), a missing `HUGGINGFACE_TOKEN`, or an image not shown to
be the code under test (`DOWNLOADER_IMAGE=` or `OT_RELEASE_TEST_ALLOW_STALE_IMAGE=`) is
**not-measured**, never a pass. A failure on such an image is still reported as a failure,
which is how a historical image is re-examined:

```bash
DOWNLOADER_IMAGE=davidamacey/opentranscribe-backend:v0.6.0 \
  ./scripts/release-tests/test-cold-model-download.sh     # exits 1: pyannote(rc=1)
```

Further guarantees:

- **The root must be empty.** A reused `TEST_ROOT` (or a caller's `COLD_CACHE_ROOT`) is refused
  as not-measured, so warm weights or an old `groups/<group>.row` can never stand in for a cold run.
- **Every container is bounded:** `OT_COLD_CACHE_GROUP_TIMEOUT_S` (default 1800 s per group),
  `OT_COLD_CACHE_PROBE_TIMEOUT_S` (300 s) and `OT_COLD_CACHE_DEADLINE_S` (5400 s for the run).
  A deadline records rc 124 (fail) or leaves the group missing (not-measured), stops the
  container with `docker stop`, and never produces a pass.
- **A group that exits 0 but prints downloader error lines fails** (the redaction group's
  `partial`). Weights are checked per repo against the files its loader opens (pyannote's
  segmentation, embedding and PLDA files, every shard a `*.index.json` lists), each under the one
  cache root the app reads it from.
- **The script's provenance is recorded** (`git hash-object`), and an uncommitted
  `download-models.py` is unverified.
- **D runs before the live stack is stopped** (after the stop is approved), so its minutes
  are not downtime. Under `release.sh run` it starts earlier still, beside `scan` (see
  [How `run` schedules the stages](#how-run-schedules-the-stages)). Its multi-GB cache is removed once Scenario A has seeded (and from the exit
  trap), using the image under test by image ID; `REPORT.md` and the TSVs are kept.
- **CPU only.** A downloader regression that appears only on a GPU is not covered.

When D passes all three criteria, `rehearse` exports `OT_COLD_CACHE_SEED` and Scenario A seeds its model
cache from D's output instead of the warm shared cache, so A transcribes on weights the shipped
downloader fetched. When D fails, A falls back to the shared cache and still measures the install
on its own. `WHISPER_MODEL` and `OPENSEARCH_MODELS` default to the same values in both, which is
what makes the hand-over complete. Lite (C) is not seeded from D: no lite install runs
`download-models.py` (its diar-native export comes from the lite image's own `diar-server`).
Evidence lands in `TEST_ROOT` (`groups.tsv`, `artifacts.tsv`, `hardlink.tsv`, `groups/<group>.log`,
`REPORT.md`); read it through `scripts/release-tests/lib/cold-model-download.py outcome`.

Scenarios A and C install by **downloading** the `release-manifest.txt` files from the branch
under test (`TO_BRANCH`, defaulting to the current branch). `rehearse` therefore refuses (exit
3) when that branch is not on `origin` — push the branch first.

**Neither takes a version argument.** They discover what to test:

- **TO** comes from the `VERSION` file. It has to: when they run, the new tag
  does not exist yet and the new images are not on Docker Hub.
- **FROM** is DERIVED as a **set**, not a single value (issue #783): the newest
  git tag with published Docker Hub images from each of the last
  `OT_UPGRADE_SOURCE_MINORS` (default **2**) minor series strictly below TO. For
  v0.5.0 that set is `{v0.4.1, v0.3.3}`. A patch TO collapses to a single hop —
  a patch adds no Alembic revisions, so a second hop would re-measure the same
  migration chain at full price for no extra coverage.

This is deliberate. GitLab deleted their equivalent CI job because it read the
previous version from a checked-in file that went stale, and silently validated
an upgrade nobody was performing.

`test-upgrade.sh` **re-execs itself once per derived source** (never an
in-process loop — a `gr_die` in any hop must not lose the evidence about the
*other* hops), tearing its own stack down between hops so the next one can bind
the same stock names and ports. Each hop's evidence lands under its own
`TEST_ROOT/from-<version>/`; a roll-up `REPORT.md` + `hops.tsv` land at the
top-level `TEST_ROOT`. `./scripts/release-tests/test-upgrade.sh --list-sources`
prints the set that would be used and starts nothing (no docker, no
containers — only Docker Hub manifest lookups), so you can sanity-check the
derivation before committing to a multi-hour run.

Overrides: `FROM_VERSION` (singular) pins exactly one hop and disables the
dispatcher entirely; `TO_VERSION` overrides the target; `FROM_VERSIONS`
(plural, space-separated) REPLACES the derived set outright and still runs
once per listed source. `FROM_VERSIONS` is an override of the derivation, not
what "enables" multi-hop — the derivation runs on its own, is what keeps the
**oldest supported** upgrade path exercised as auto-detection moves FROM
forward, and is the mechanism that closed the second half of this
pattern (see the admonition above): a documented feature that did not exist.

:::warning[The live stack must be stopped]
The scenarios run under the installer's stock container names and ports
5173-5180 **by design**, so they exercise exactly what a real user gets. They
cannot run alongside a live deployment. `./scripts/release.sh rehearse` will stop
the stack (`./opentr.sh stop`, data preserved) and restart it afterwards, but only
with approval: `--yes`, `RELEASE_AUTO_STOP_STACK=true`, or an interactive `y`. With
none of those and no tty it refuses with exit 3 and prints the command. Any other
stack holding the stock ports, including an `otfresh-*` fresh stack, is also exit 3
(`live-stack-stopped`), naming the owning project and its exact stop command
(`./opentr.sh stop --fresh <name>`); `rehearse` does not auto-stop those, and
`preflight` warns about them. The
individual scenario scripts never stop anything: `lib/guardrails.sh` refuses to start
if any `opentranscribe-*` container exists or any of those ports is bound. It
also refuses any path under the live data directories and requires an
`I UNDERSTAND` confirmation.

For a stack that runs *beside* the live one, use
`./opentr.sh start dev --fresh <name> --port-offset N` instead.
:::

:::tip[Non-interactive or backgrounded runs need `--yes`]
The `I UNDERSTAND` confirmation above reads from a tty. Under a backgrounded or
otherwise non-interactive invocation there is no tty to read from, and the prompt
fails with `No such device or address` rather than hanging. Pass `--yes` to skip
it (both scripts also accept `--cleanup`, `--force`, and `test-upgrade.sh` also
takes `--no-rollback`/`--only-rollback` — see each script's own `--help`).
`scripts/release/65-rehearse.sh` already passes `--yes` on every scenario when
driven through `./scripts/release.sh rehearse`.
:::

### What the upgrade scenario proves

An upgrade is not only a database check. The scenario asserts:

| Category | Assertion |
|---|---|
| Migration | Alembic head advanced, and equals the single head derived from the chain |
| Prior schema | The FROM release's head **measured** off the running stack equals the head **derived** from that release's own migration chain |
| Data integrity | Row counts, MinIO ETags, per-file transcript prefixes, speakers |
| **Running version** | `/api/version` equals the version under test, and is not `"unknown"` |
| **API routes** | No `METHOD /path` present before the upgrade is missing after — route existence only, not field, parameter or type compatibility (that is `backend/openapi.json`, diffed per-PR in CI) |
| Search | The OpenSearch ML model is `DEPLOYED`, not a silent BM25 fallback |
| **New work** | A file uploaded **after** the upgrade transcribes, produces segments, and becomes searchable |

The running-version assertion is what turns "a container started" into "the new
code is running": with `pull_policy: never` and local tag pinning, a silently
stale image would otherwise pass every data assertion against the **old** binary.

The new-work assertion (phase 11) covers the opposite blind spot. Everything
else here inspects data at rest, so **a migration that preserves every existing
row while making every INSERT fail is a total upgrade failure that phases 6-10
report as a clean pass.** Phase 11 uploads a file that was deliberately *not*
seeded before the upgrade and requires it to complete — which is what exercises
the Celery workers under the new image, the ASR stack, the OpenSearch mapping,
and the post-migration insert path.

The upgrade rehearsal's API-routes check proves no endpoint vanished between FROM and TO — it
says nothing about whether an endpoint that still exists still means the same thing. A response
field changing type, or disappearing, passes this check cleanly: it only ever diffs the set of
`METHOD /path` pairs, never their request/response shapes. That is what `backend/openapi.json`
is for — every PR that changes a schema must regenerate it (`backend/venv/bin/python
scripts/generate-openapi.py --write`), and CI's `OpenAPI snapshot is current` step fails the
build if a schema-affecting change lands without a matching regeneration. Read the diff on a
schema PR: it is a **reviewable record of what changed**, not a breaking-change classifier — it
does not tell you whether a change is safe, only that a human is being shown it.

### Test media

The scenarios read `TEST_MEDIA_DIR` (default
`/mnt/nvm/opentranscribe-test-runs/test-media`), sorted; the first two files are
seeded into the FROM release, and the first unseeded file is what phase 11
uploads after the upgrade. **Sorted** matters: `find` returns directory order, so
without it, which files get seeded varies per run and phase 11 cannot reliably
reserve an unseeded one.

Supply at least three files, and prefer real multi-speaker material — diarization
is only meaningfully exercised by content that has more than one speaker.
`TEST_MEDIA_MAX_SIZE` (default `100M`) bounds run time; it was previously a
hardcoded `5M`, which silently excluded every realistic sample.

### Cleanup and your data

`--cleanup` removes containers, volumes, networks and the test root. Because the
scenarios run under the installer's **stock** project name, their volumes are
called `opentranscribe_postgres_data` and so on — the same names a real
deployment uses. Deleting by name would therefore be indistinguishable from
deleting a user's database, so cleanup never does that. It removes a stock-named
resource only when all three hold:

1. preflight recorded it as **absent before this run**, so the run created it,
2. it carries no `.opentranscribe-live-data` marker (probed **inside a
   container** — a volume's mountpoint is root-owned, so a host-side check
   silently reports "no marker" for every volume), and
3. no container is using it.

No ownership record means no authority to delete, which is what protects a
machine whose live deployment happens to use named volumes. Bind-mounted data —
including the NAS MinIO dataset — is not addressable by `docker volume rm` at
all, and is separately listed in `GR_PROTECTED_PATHS`.

`scripts/release-tests/selftest-cleanup.sh` runs these rules against real
volumes. It is worth running after any change to `guardrails.sh`: on its first
execution it caught the marker check deleting a volume it should have refused.

## Version facts are derived, never recorded

- **The Alembic head** comes from the `down_revision` graph
  (`scripts/release-tests/lib/alembic-head.py`), including for the FROM release,
  read from that release's own worktree. There is no table to keep updated.
  `expected-schemas.tsv` used to hold this and was deleted.
- **Version agreement** across `VERSION`, `pyproject.toml`,
  `frontend/package.json`, `frontend/package-lock.json` (**both** version fields),
  the CHANGELOG section, and the git tag is checked by
  `scripts/release/check-version-consistency.py`, which also runs as a pre-commit
  hook and a unit test.

## Checking the live docs site

The docs site is deployed by `.github/workflows/deploy-docs.yml` only on a push to master that touches
`docs-site/**` or `VERSION` (plus a daily schedule), so a deploy queued behind a GitHub Actions incident leaves
the site on the previous release with no failing check. As the last step of closing a release, run
`python3 scripts/check-docs-live.py --wait-seconds 600 --use-gh`. It derives its expectations from the
checkout (the `VERSION` file, the newest blog post, the newest `upgrading-to-X-Y-Z` page, the key pages in
`sidebars.ts`) and checks the live version badge, those pages, the sitemap and the deploy's freshness. Exit
codes: 0 ok, 1 a check failed, 3 the site was unreachable. A deploy still inside the grace window
(`--grace-minutes`, default 90) is reported as `PENDING`, not as a failure. The `Docs Live Check` workflow
(`docs-live-check.yml`) runs the same script after every `Deploy Documentation` run and every 6 hours, and
opens or updates one issue titled "alert(docs): live docs site is stale or broken", closing it when a later
run passes.

## What CI does

`.github/workflows/release-validate.yml` runs on tag pushes, on PRs touching
release-relevant paths, on a schedule, and on manual dispatch. It validates **metadata**, not images: version agreement,
the Alembic chain, the deployment matrix, that every `release-manifest.txt` path
is fetchable at the tag, shellcheck, an empty-database migration, and the docs
build.

It deliberately **does not create the GitHub release**. Images are pushed from a
workstation after the tag, and the installer resolves "latest" from the GitHub
Release — publishing it in CI would point new users at a version whose images do
not exist yet. `finish` owns that, and refuses until this workflow is green.

**`release/**` gets the same coverage as `master`.** A hotfix PR merges onto
`release/<major>.<minor>`, not `master`, and that branch produces the next tag
— it must not be able to land machine-unreviewed code. `pre-commit.yml` and
`release-validate.yml` trigger on pull requests into `release/**`; `seam-guard.yml`
triggers on both pull requests into it and pushes to it, matching how it already
covers `master`. A GitHub ruleset on `release/*` additionally blocks force-push,
branch deletion, and direct pushes without a PR.

:::note[Why publishing is local]
The backend production image is ~13.8 GB. GitHub's free runners cannot build it.
`.github/workflows/docker-publish.yml` is now **retired** entirely (issue #680): it
was a second publisher using the old `:latest-amd64` / `:latest-arm64` grammar, and
its final step assembled `:latest` by hand — which would overwrite the index
`promote` had copied by digest, silently breaking the ":latest and :vX.Y.Z are the
same bytes" guarantee. Publishing happens only through `./scripts/release.sh`.
ARM64 legs use a remote builder over SSH (`scripts/setup-remote-builder.sh`), which
turns 2-3 hours of QEMU emulation into roughly 20 minutes of native build.
:::

### What gets published, and under what tags

Capability lives in the **repository** and is restated in the **tag**. Do not copy this
table into another file — `./scripts/docker-build-push.sh list-platforms` prints it, and
`80-publish.sh` derives its checks from that command rather than from any hardcoded
architecture list:

| Repository | Capability | Legs published | Index | `:latest` |
|---|---|---|---|---|
| `opentranscribe-backend` | `cuda` | `vX.Y.Z-cuda-amd64` | `vX.Y.Z` | digest-copy of index |
| `opentranscribe-backend-lite` | `cpu` | `vX.Y.Z-cpu-amd64`, `vX.Y.Z-cpu-arm64` | `vX.Y.Z` | digest-copy |
| `opentranscribe-frontend` | — | (no capability legs) | `vX.Y.Z` | digest-copy |
| `opentranscribe-docs` | — | (no capability legs) | `vX.Y.Z` | digest-copy |

A fifth table row, `blackwell` (arm64, GPU-generation-gated), appears in `list-platforms` but is
built only by an explicit `docker-build-push.sh blackwell`; `build` and `publish` skip it, so a
release never publishes it and it never carries `:vX.Y.Z` or `:latest`.

`vX.Y.Z-cuda-arm64` is **reserved in the grammar but not built**: there is no aarch64 CUDA
torch wheel at the pinned version, `onnxruntime-gpu` publishes no aarch64 wheels at all, and
diar-native ships no CUDA arm64 build of its sidecar. So the full image is **amd64-only**, and
`opentranscribe.sh` defaults an arm64 host to the lite image with an explanation.

`publish` first proves it is pushing the validated bytes: every declared leg must be in
the build stage's record (`.release/<v>/legs.tsv`) with an unchanged local image ID
(criterion `built-legs-match-ledger`, checked for all legs before any push), each pushed
leg is read back from the registry (`registry-digest-matches-pushed`: the leg tag and the
index both resolve to the digest `docker push` reported) and its config digest must equal the
built image ID (`registry-leg-matches-built-image`). The arm64 legs were `--load`ed from the
remote builder into the local daemon and are pushed from there. On a classic-store (overlay2)
daemon the manifest is regenerated at push time, so the registry manifest digest is not the
one BuildKit exported; the image config (hence the image ID) is the identity that survives,
and that is what is compared. Then it verifies structure, not just existence — the pre-#680 check only grepped the
manifest for an architecture string, which a *degraded but present* arm64 leg passes:

1. each `-<cap>-<arch>` leg tag declares **exactly one** platform, the declared one;
2. each `vX.Y.Z` index declares **exactly** the declared platform set — a missing platform
   fails **and so does an extra one**;
3. legs of the **same** capability are equivalent: identical layer count, size ratio within
   1.25 (lite/frontend/docs) or 2.00 (full). Never compared across capabilities — the whole
   point is that a CUDA image and a CPU image have no reason to be the same size, which is
   why "arm64 is 8.4× smaller" went unnoticed for as long as it did.

## Signing the published images

Published images are signed with [cosign](https://docs.sigstore.dev/cosign/signing/signing_with_containers/)
using a key the project owner holds (keyed signing; signing from a CI workflow identity is a later
step). Design, the measured behaviour of the pinned cosign and every flag's source:
`docs/design/container_image_signing_plan.md`. What users do with the result:
[Verify our container images](../operations/verify-images.md). The key itself, and the one
rotation procedure, are in [Release signing key](#release-signing-key) below.

How it fits the stages:

- **Signing is by digest, and the digest is the one that was checked.** `publish` reads each
  `vX.Y.Z` index digest once, right after `imagetools create`, runs its structure checks against
  `repo@sha256:...`, and signs that same digest with `cosign sign --recursive` (so every platform
  image in the index is signed too). The helper (`scripts/lib/image-signing.sh`) refuses a tag
  reference.
- **`:latest` is never re-signed.** `promote` resolves `:vX.Y.Z` once, verifies `repo@digest`,
  copies that digest to `:latest`, then asserts `:latest` resolves to it and verifies `:latest`
  (`latest-signature-verifies`). A signature belongs to the digest, so the copy keeps it. Never
  re-tag, re-assemble or rebuild an index after it is signed.
- **Fail closed.** `publish` checks signing readiness before it pushes anything
  (`image-signing-ready`, exit 3): the pinned cosign, `COSIGN_KEY` (mode 0600, outside the
  checkout), `COSIGN_PASSWORD` (always required, nothing prompts), a public key committed in
  `security/keys/`, and the private key must derive one of the committed public keys. No key,
  nothing is published. `preflight` runs the same check as an early warning.
- **`smoke` verifies** every published index with `cosign verify --key <each key of security/keys>`
  (`published-signatures-verify`, blocking) before it runs any image, plus each leg's SBOM
  attestation (`sbom-attestations-verify`, warn).
- **SBOM attestation** (`sbom-attested`, warn): each leg's CycloneDX SBOM from the scan stage is
  attached to the leg digest with `cosign attest --type cyclonedx`. It is warn-level until one real
  release has shown how Docker Hub and Rekor handle the size; if Rekor rejects an envelope, attest
  SBOMs with a signing config that has no Rekor and keep the image signatures as they are.
- **Public transparency log.** Nothing overrides cosign's default (public-good) signing config:
  `cosign sign --key` uploads the signature to Rekor and users verify with plain
  `cosign verify --key`. The entry holds the digest, the signature, the public key and the time; a key
  carries no identity and there is no OIDC step, so nothing about a person is uploaded. Entries are
  permanent. Sources: the cosign 3 [signing](https://docs.sigstore.dev/cosign/signing/signing_with_containers/)
  and [verifying](https://docs.sigstore.dev/cosign/verifying/verify/) pages, `cosign sign --help`
  for v3.1.6 ("sign a container image and upload to the transparency log: cosign sign --key
  cosign.key <IMAGE DIGEST>"), and the Rekor `hashedrekord` entry type
  ([types](https://github.com/sigstore/rekor/blob/main/types.md): hash, signature, public key).
  `publish` therefore needs network access to rekor.sigstore.dev; signing is its last step and is
  safe to re-run if the log is unreachable.
- `scripts/docker-build-push.sh` in push mode (not the release flow) signs the digest of what it
  pushed and refuses to start without a key; `DRY_RUN=true`, `BUILD_MODE=local` and `dev-<sha>` tags
  need none.

### Updating the pinned cosign

1. Read the new release's `cosign_checksums.txt` from the
   [cosign releases](https://github.com/sigstore/cosign/releases).
2. With the currently pinned cosign, verify the new binary as the
   [installation page](https://docs.sigstore.dev/cosign/system_config/installation/) shows:
   `cosign verify-blob cosign-linux-amd64 --bundle cosign-linux-amd64.sigstore.json
   --certificate-identity keyless@projectsigstore.iam.gserviceaccount.com
   --certificate-oidc-issuer https://accounts.google.com` must print `Verified OK`.
3. Update the version and four SHA-256 values in `scripts/lib/cosign.pin`, re-run
   `scripts/install-cosign.sh`, and run a signing rehearsal against a scratch registry before the
   next release. Flags changed between cosign majors (v3 made a signing config the default), so a
   bump is a reviewed change; the flag list in `backend/tests/unit/_cosign_v3_1_6_flags.json` is
   regenerated from `cosign <command> --help` of the new version.

## Release signing key

**One cosign key pair signs everything.** Every release signs the container images (and their SBOM
attestations) and the update file list with the same key, through the same pinned cosign
(`scripts/lib/cosign.pin`, installed by `scripts/install-cosign.sh`) and the same default signing
config, so both signatures are also recorded in the public Rekor log. The private key is held by the
owner, never stored in the repository, and supplied as **one variable pair**:

```bash
export COSIGN_KEY=~/secure-dir/cosign.key     # path, mode 0600, outside every checkout
read -rs COSIGN_PASSWORD && export COSIGN_PASSWORD
```

`security/keys/*.pub` is the keyring for both: the images are verified against every key in it
(`scripts/lib/image-signing.sh`), and the keyring embedded in `scripts/lib/release-verify.sh` and in
`setup-opentranscribe.sh` is generated from it. `scripts/release/signing-keys.sh` is the one tool that
edits it (`add-public`, `remove`, `list`, `sync`, `check`).

Every release publishes `release-artifacts.sums` (SHA-256 of each file in `release-manifest.txt`, taken from
git at the tag) and its signature as assets of the GitHub Release. The installer and `update-full` verify
them with the public key embedded in the scripts and refuse to install otherwise (fail closed). The
updater verifies the detached ECDSA P-256 signature locally with OpenSSL (`openssl dgst -sha256 -verify`,
FIPS-approved, no download of a verifier); the same signature is also in Rekor, which `cosign sign-blob`
uploads it to, so it is publicly auditable but the updater does not depend on the log. Design and tool
choice: `docs/design/update_signing_plan.md`.

**One-time setup (owner):**

```bash
scripts/install-cosign.sh                       # the pinned cosign (checksum-verified)
cd ~/secure-dir && cosign generate-key-pair     # writes cosign.key (encrypted) and cosign.pub
cd <checkout> && ./scripts/release/signing-keys.sh add-public ~/secure-dir/cosign.pub   # security/keys/cosign.pub + sync
./scripts/release/signing-keys.sh check
```

Commit `security/keys`, `scripts/lib/release-verify.sh` and `setup-opentranscribe.sh` together. Keep
`cosign.key` and its password in **different** places in the password manager (a key stored with its
password protects nothing), and make an offline backup of both. Losing the key means every later release
is signed by a new key and users must be told; leaking it means a revocation notice and a new key.
`*.key` is git-ignored; never commit it. The `verify` stage fails (`signing-keyring-ready`) while the
keyring is empty or differs from `security/keys`, and `test_release_signing_verify.py` fails on the same
drift.

**Each release:**

```bash
./scripts/release.sh publish vX.Y.Z --yes     # signs the images after the indexes are assembled
./scripts/release.sh finish X.Y.Z --yes       # signs release-artifacts.sums with the same key
unset COSIGN_PASSWORD
```

`release.sh run` passes the environment through. If `publish` fails after the push with
`images-signed` failed, the images are on Docker Hub **unsigned**: fix the key and re-run `publish`
(pushing the same legs again is idempotent), and do not `promote`. Without a usable key (unset,
group/world-readable, inside the checkout, not in `security/keys`) `finish` fails before
`gh release create` with `release-signing-key-configured`. `sign-artifacts.sh <version> --dry-run`
checks the keyring and builds the hashes without a key.

**Rotating the key (one procedure for images and updates).** Publish always signs with the one key in
`COSIGN_KEY`; verification accepts every key in `security/keys/*.pub`, so a rotation is a window in which
both keys are trusted.

1. Generate the new pair and add it: `signing-keys.sh add-public <new.pub>` (it becomes
   `security/keys/release-<id>.pub` next to `cosign.pub`), commit the three generated files.
2. Release N ships the keyring with **both** keys and is still signed with the **old** key, so installs
   that hold only the old key accept it, and from then on trust both.
3. Release N+1 and later are signed with the new key (`COSIGN_KEY` points at the new file). Images of
   release N keep verifying through the old key while it stays in the keyring.
4. After users have updated through release N, close the window: `signing-keys.sh remove <old
   fingerprint>` (`list` prints fingerprints). The surviving key is renamed `cosign.pub`.
5. If the key is compromised, ship the next release signed by the surviving or a fresh key with the bad
   key removed. Installs that never update keep trusting the old keyring: an inherent limit of embedded
   keys. The Rekor entries show when each signature was made, so signatures dated before the
   compromise stay distinguishable.

**The override.** Releases older than v0.7.0, and branches, publish no signed metadata; installing them needs
the per-run flag `--allow-unsigned` (installer and `update-full`). It only covers a ref with no signed
metadata at all, never an invalid signature or a hash mismatch, and is not read from the environment.
`rehearse` exports a variable naming exactly its own branch for the scenarios it runs (they install an
unreleased branch); that is for the release harness only and is not an end-user setting.

**Merge order is enforced.** The installer is served from the default branch and installs the newest
published release. After `finish` creates the GitHub Release, it runs `verify-install-paths.sh --ref <tag>`
against the real assets (criterion `signed-install-verified`, blocking). Merge the release branch to the
default branch only after that passes: the PR's `install-paths` check runs the real one-liner with no
override and stays red while `latest` has no signature. See `docs/design/v070_release_runbook.md`.

## Before you start

Cutting a release is not the place to discover a regression. Run
`./scripts/test-matrix.sh pre-release` on the branch first. It runs only the
[matrix](full-test-matrix.md) legs `release.sh` does not repeat (overlay and search-quality backend
phases, auth e2e, GPU scaling, diarization, lite topology, PKI). Do not run matrix stages 1, 3 or 4 first:
`preflight`/`verify` are Stage 1, `rehearse` is Stage 3 and `scan` is Stage 4, so running them from the
matrix runs the release twice.

`preflight` checks all of this, but knowing it saves a cycle:

- **Clean worktree** — a release must be reproducible from its tag.
- **The remote ARM64 builder** is a machine on the LAN, and its address can move.
  Preflight prints the stale endpoint and the fix rather than failing at publish
  time. The symptom to recognise: `docker buildx ls` shows the `remote-arm64` node
  as `error`, with `Get "http://docker.example.com/_ping": context deadline exceeded`.
  That host name is only Docker's placeholder for an SSH-tunnelled endpoint, not a
  setting to hunt for; it means the SSH connection to the saved address timed out
  (the machine changed network, is asleep, or SSH is off). Check
  `ssh <user>@<ip> uname -m` (it must print `arm64`), then repoint the saved address
  with `./scripts/setup-remote-builder.sh --host <user>@<current-ip>` (or
  `docker context update remote-arm64 --docker host=ssh://<user>@<current-ip>`) and
  confirm `docker buildx ls` shows the node `running`.
- **`HUGGINGFACE_TOKEN`** in `scripts/release-tests/.env.test-secrets`, or both
  rehearsal scenarios fail at their first transcription — hours in.
- **Model fixtures**: `./scripts/release-tests/provision-test-media.sh` derives
  two short real-speech clips from an asset already in the repo. The scenarios
  assert a **non-empty** transcript, so a silent or synthetic fixture fails for a
  reason unrelated to the release.

## Related

- [Upgrading](../operations/upgrading.md) — what a user runs on their deployment
- [Deployment configuration](../operations/deployment-configuration.md) — the
  permutations the matrix validates
- [Testing](./testing.md) — the suites the `test` stage runs
- [Full application test matrix](./full-test-matrix.md) — the staged local matrix this
  pipeline's stages implement pieces of

### In the repository

| File | What it covers |
|---|---|
| `scripts/release.sh` | The orchestrator — arg parsing, ledger, dispatch |
| `scripts/release/NN-<stage>.sh` | One file per stage; each runnable on its own |
| `scripts/release/release-criteria.yaml` | Gate definitions, read by the script **and** CI |
| `scripts/release/sign-artifacts.sh`, `signing-keys.sh`, `signing-lib.sh` | Release signing: sign the file list, manage the embedded keyring |
| `scripts/lib/release-verify.sh` | The verifier (sourced by `opentranscribe.sh`, embedded verbatim in `setup-opentranscribe.sh`) |
| `scripts/release-tests/` | The four rehearsal scenarios + `lib/guardrails.sh` |
| `scripts/release-tests/selftest-cleanup.sh` | Numbered cases over the harness's own destructive paths; prints a pass/fail tally — **run after any `guardrails.sh` change** |
| `.claude/skills/release/SKILL.md` | The agent-facing interface |
| `docs/RELEASE_PROCESS.md` | Historical pointer — superseded by this page |
| `CLAUDE.md` → "Cutting a release" | The short version agents read first |
