---
title: Releasing
description: How an OpenTranscribe release is cut, gated, and published — the staged orchestrator, the criteria file, and the four rehearsal scenarios.
---

A release is a set of **independently runnable, skippable, resumable stages**
driven by `scripts/release/release.sh`. Nothing here is a checklist you follow by hand;
the mechanics are code, and the gates fail loudly.

:::info[Why it works this way]
The process used to be three markdown checklists that disagreed with each other, and a rule
nothing enforced was silently skipped. Every rule below is therefore either **derived at run
time** or **enforced by a check**, so nothing depends on remembering. A test fails on any
documented knob that nothing reads.
:::

## The command

```bash
./scripts/release/release.sh status              # where am I?
./scripts/release/release.sh reset 0.5.0         # clear the ledger before a real run
./scripts/release/release.sh explain publish     # what does this stage do, and is it reversible?
./scripts/release/release.sh preflight           # seconds — fails fast on the usual suspects
./scripts/release/release.sh run 0.5.0 --yes     # the whole sequence (without --yes it stops at `tag`, exit 4)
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
| `--serial` | `run` only: keep the strictly ordered schedule (also `RELEASE_SERIAL=1`). Default: `build` first, then `test` beside `scan` when both are selected |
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

### Driving it from a script or CI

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
./scripts/release/release.sh verify 0.5.0 --json | jq -e '.status'
```

```json
{"stage":"scan","version":"v0.5.0","status":"fail",
 "criteria":[{"id":"no-critical-cves","status":"fail","actual":22,"expected":0}],
 "next":["--force-scan \"reason\"","fix the findings and re-run"]}
```

`next[]` enumerates the **legal moves** from that state — it exists so automation
recovers with a supported action instead of inventing one.

`./scripts/release/release.sh status --json` returns the whole ledger, which is the
resume point after an interrupted run.

### Overriding a gate

A gate can be overridden, never silently:

```bash
./scripts/release/release.sh scan 0.5.0 --force-scan "why this is acceptable"
```

The reason is **mandatory** — there is deliberately no bare `--force`, because an
override with no recorded justification is the thing the mechanism exists to
prevent. The stage is recorded as `overridden` with the operator and the reason,
not as a pass, and it surfaces in the readiness report.  The posture is not "no
exceptions"; it is "no *undocumented* exceptions".

`--force-<stage>` works for any stage, and an unknown stage name is rejected
rather than silently ignored.

## Host-arch-only builds

When the remote arm64 builder is slow or unreachable, `./scripts/release/release.sh run X.Y.Z --host-arch-only`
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
| `verify` | Fast gate: consistency, deployment matrix, manifest, structural tests, docs build, visual-baseline freshness, dependency audit (no critical/high advisory in the release tree) | no |
| `build` | Local images with the version build-args — **pushes nothing**. `BUILD_TIME` and `SOURCE_DATE_EPOCH` come from the commit (`scripts/lib/build-identity.sh`), so one commit builds to one set of image IDs. Writes `legs.tsv` and `legs.meta` (sha, clean tree, host-arch-only) and, on a re-run at the same clean HEAD whose leg tags still name the recorded IDs, reuses them instead of building (`RELEASE_BUILD_FORCE=1` rebuilds). Opt-in `OT_BUILD_HOST_CONCURRENT=true` (default off, `OT_BUILD_HOST_JOBS`, default 2) builds the host-arch legs concurrently with per-leg logs replayed in order; every leg must still pass | no |
| `test` | `run-dev-tests.sh --backend-only --e2e-smoke` (the integration gate plus the smoke E2E subset) on its **own isolated `--fresh` stack**, running the **legs `build` made** (`start dev --fresh rel-<version> --local-images vX.Y.Z`: the dev chain the suites are written against, on the shipped backend and engine images; it exits 3 when `legs.tsv` is missing), started once with the union of the overlays both `run-dev-tests.sh` calls need (asked via `--print-overlay-flags`, so neither call recreates the app tier) (name `rel-<version>`, port offset 400, NAS overlay never loaded, destroyed before and after with `fresh-destroy --keep-images`; the dev stack is neither needed nor touched). Override with `RELEASE_TEST_FRESH_NAME`, `RELEASE_TEST_PORT_OFFSET`; `RELEASE_TEST_KEEP=1` keeps it for diagnosis. A **preflight** runs before the build and again once the stack is healthy and exits 3 with the reason if: another `release.sh`/`run-dev-tests.sh`/`run-integration-tests.sh` or another `otfresh-*` stack is running; a scratch OpenSearch index takes over `RELEASE_TEST_OS_MAX_SECONDS` (5) to create and delete, or any cluster/index block is set; the data volumes are not tmpfs; or 1-min load is not below `RELEASE_TEST_MAX_LOAD` (40). It clears nothing. It records the image ID of every running service (`scripts/test/stack-images.py`, `tested-images.tsv`) and requires the backend and `ot-engine` IDs to equal the host-arch legs in `legs.tsv` (criterion `tested-images-recorded`). The engine role smoke runs once per stage: the second `run-dev-tests.sh` call gets `OT_ENGINE_SMOKE_AT_ENTRY=parent` | no |
| `scan` | Reports are staged in the gitignored `.release/<version>/scan-reports/` (override `OT_SCAN_DIR`), so a scan never dirties tracked files; only `finish` copies the publishable set into `security/reports/`. Trivy/Grype against the **locally built** images, plus `scripts/guards/check-image-hygiene.sh` on every per-leg tag (`images-carry-no-dev-artifacts`: a leaked `mutants/`, test DB, cache, key or `.env` fails; an image it cannot inspect is `not-measured`). Vulnerability DBs are fetched once and pinned for every leg (`trivy image --download-db-only`, `grype db update`; `SCAN_DB_UPDATE=false` uses the DB on disk), and both DB versions are recorded in each `*-scan-verdict.json`. Components scan as background jobs (`SCAN_JOBS`, default 3, Trivy on `--cache-backend memory` while concurrent); inside a leg Trivy starts beside syft and only Grype waits for the SBOM. Every tool logs a `[scan-time]` start and end line per tool per leg | no |
| `rehearse` | Cold-cache model download, then fresh-install, upgrade and lite-mode scenarios; **needs the live stack stopped** (it can stop and restore it for you, with approval). By default it installs from `origin/<branch>` and requires that to equal HEAD; `RELEASE_REHEARSE_SOURCE=local` installs from the local commit instead (see [Rehearsing an unpushed commit](#rehearsing-an-unpushed-commit)) | no |
| `tag` | Refuses unless the ledger's `test`/`build`/`scan`/`rehearse` steps are `done` or `overridden` **at HEAD, or at an ancestor with only evidence-neutral paths changed since** (`artifacts-match-tagged-commit`; the per-stage neutral set is `evidence_neutral_paths` in `release-criteria.yaml`: CHANGELOG, `docs/**` and root `*.md` for all four, plus `docs-site/**` and `.release/**` for `test`/`rehearse` only because the docs image bakes `docs-site/` in; every stale stage named; `--force-tag "reason"` overrides). A commit that touched only `backend/tests/**` on top of those keeps `build`/`scan`/`rehearse` evidence only when every leg's local image ID still equals the one `build` recorded (`legs.tsv`) and `scripts/release-tests/**` is byte-identical; the reuse is written to `steps/<stage>.reuse` and `test` always re-runs. Then `shipped-images-equal-tested`: the host-arch backend and engine legs in `legs.tsv` must be, by image ID, the images `test` recorded running (`scripts/release/tested-legs-lib.sh`, the check `test` made); a rebuild after `test` fails here (missing record = not measured). Then annotated tag + push; cuts `release/<major>.<minor>` from the tag, or on a patch fast-forwards it to the tag (plain push, never forced; a branch that has diverged is refused with exit 1) | **yes** |
| `publish` | Pushes the **already-built** legs (`docker push`, no rebuild, no re-scan) and assembles the `:vX.Y.Z` indexes; `:vX.Y.Z` only. Refuses before any push (exit 3) unless it can [sign](./release-signing.md#signing-the-published-images); then signs each index by digest and attaches each leg's SBOM as an attestation | **yes** |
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

## Rehearsing an unpushed commit

The scenarios download every `release-manifest.txt` file from `<raw base>/<branch>/`, by default
`raw.githubusercontent.com`, so the default (`origin`) mode needs the branch pushed and equal to HEAD.
`RELEASE_REHEARSE_SOURCE=local ./scripts/release/release.sh rehearse X.Y.Z` serves the local commit instead:
`scripts/release/rehearse-local-source.sh` refuses a tree with uncommitted tracked changes, extracts
`git archive HEAD` of the manifest's files under `.release/<version>/rehearse-src/`, and serves them as
`<base>/vX.Y.Z/<path>` from Python's `http.server` wrapped in TLS on a free `127.0.0.1` port (a throwaway
certificate, trusted through `CURL_CA_BUNDLE`; the installer fetches the signed file list over https only).
It builds `release-artifacts.sums` for HEAD with the same builder `finish` signs, signs it with a throwaway
P-256 key (never the release key, which only signs at `finish`), and gives the scenarios HEAD's installer
with only its embedded keyring replaced by that key; it fails unless the copy differs from HEAD nowhere
else. Scenarios A and C then install `OPENTRANSCRIBE_VERSION=vX.Y.Z`, the path a real `--version` user
takes, with the signature and per-file hash checks on and no `--allow-unsigned`. Before any scenario
runs, every served file is compared with `git show HEAD:<path>` and passed through the installer copy's
own signature check. The server stops with the stage. Use `origin` (the default) for the real release run;
the published key's half of the check is `finish`'s `signed-install-verified`.

## How `run` schedules the stages

`run` executes the selected stages in order: `build` first and alone, because `test` runs on the legs it
makes. Then, when `test` and `scan` are both selected, `test` (its own fresh stack) runs in the background
beside `scan`; both only read the built images. A failed `build` runs neither. The stage scripts and
their arguments are unchanged; only the schedule is. Output of the background `test` goes to
`.release/<version>/logs/test.log` (`test.json` with `--json`). Both branches always finish and every
failure is reported, not only the first; `rehearse` and the later stages start only after both. `--serial`
restores the old order. With `rehearse` selected, Scenario D (the cold-cache model download) starts right
after `build`, beside `scan` (`65-rehearse.sh --cold-cache-only`, log in `cold-cache.log`); `rehearse`
reuses that evidence only when the recorded backend image ID equals the current image's and the oracle
passes both D criteria, and otherwise runs D itself.

**One dev-stack stop for `rehearse` through `smoke`.** When both are selected, `run` sets
`RELEASE_DEFER_STACK_RESTORE=1`: `rehearse` stops the dev stack (with `--yes` or
`RELEASE_AUTO_STOP_STACK=true`), leaves it down, and records
`.release/<version>/stack-stopped-by-release`; `smoke` uses the same approval rule (it no longer only
refuses) and restarts the stack when it ends. If the run stops early, release.sh's exit path restores the
stack when that marker exists. A stack you stopped by hand has no marker and is never started by the
release. Opt out with `RELEASE_DEFER_STACK_RESTORE=0`. The shared logic is
`scripts/release/live-stack-lib.sh`.

**The final gate is `release.sh test`.** For a release candidate the backend phase is
`./scripts/release/release.sh test <version>` run in the checkout the release is cut from, not a separate
`run-integration-tests.sh` pass: the release test's flags are a superset, so running it once covers
both. Then `./scripts/release/release.sh run <version> --from build`; `tag` accepts a `test` entry at HEAD or
at an ancestor with only evidence-neutral changes since.

**What `test` does and does not cover.** `test` exercises the dev images (bind-mounted source), not the
release images. Only `rehearse` runs the release images, with a feature subset, and only `smoke` runs what
was pulled from Docker Hub (amd64 install; the lite arm64 probe runs over the remote context).
`rehearse` also runs `nginx -t` in the frontend and docs arm64 legs on the arm64 host before anything is
pushed (criterion `arm64-web-legs-run`, blocking: with no reachable `remote-arm64` context it fails with a clear message and the recorded way past it is `--force-rehearse "reason"`).

## Running the test stage

The `test` stage runs the dev gate against its own isolated `--fresh` stack, never the dev stack or
live data, so its verdict does not depend on what a long-lived database happens to hold. It may run
beside `build` then `scan`. Closing a release (git, docker, scratch, records, milestone) has a
mechanical half in `scripts/release/release-tidy.sh`, which lists by default and acts only with `--yes`,
delegating every deletion to `git branch -d`, `./opentr.sh fresh-destroy` (`rel-*` stacks only),
`./opentr.sh test-cleanup` and `cargo clean --target-dir` (worktree build output). It also removes old
rehearsal run folders (the newest per kind stays) and a stale full-copy engine model cache, and refuses
both while a rehearsal is running. The runs folder defaults to `<main checkout>/.test-runs`
(`OT_TEST_RUNS_DIR` overrides it), on the same filesystem as `models/` so the rehearsal's model cache
hard-links the pinned weights instead of copying them.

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
./scripts/release/release.sh run 0.5.1 --patch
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

The rehearsal scenarios: see [Release rehearsal scenarios](./release-rehearsals.md).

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

## Bumping a pinned image

Every image the build or the stack pulls is written `image:tag@sha256:<digest>`: the tag for
the reader and for Dependabot, the digest for what actually runs. That covers each external
`FROM`, `COPY --from=<image>` and `# syntax=` line of every Dockerfile, every third-party
`image:` line of the compose files, the CI Postgres services, and `OT_HELPER_IMAGE` (the base
file's Redis image, which the managers' ownership repairs run in). The tests that hold it:
`test_dockerfile_rules.py`, `test_compose_third_party_images_pinned.py`,
`test_compose_image_pins_watched.py` (proxy nginx equals the frontend and docs bases),
`test_helper_image_pin.py` and `test_workflows_pinned.py`.

**Who bumps.** Dependabot. Its `docker` entries (`/backend`, `/frontend`, `/docs-site`,
`/engine`, `/deploy/compose/dev/keycloak`, `/frontend/ffmpeg-wasm-build`) rewrite `FROM`
lines; its `docker-compose` entry rewrites the compose files. For a reference written as
`tag@digest` it updates both together.

**By hand** (a security fix before Dependabot's run, or a reference Dependabot does not read):

1. Read the digest of the image index from the registry. This reads metadata and builds
   nothing:

   ```bash
   docker buildx imagetools inspect nginx:1.31.10-alpine3.24 --format '{{json .Manifest}}'
   ```

   The `mediaType` must be an image index (`application/vnd.oci.image.index.v1+json` or
   `application/vnd.docker.distribution.manifest.list.v2+json`) and `manifests` must list
   every platform `./scripts/build/docker-build-push.sh list-platforms` names for the images
   built from it. Take the top-level `digest`, never one platform's: a single-platform digest
   breaks the multi-arch build.
2. Replace the reference everywhere it appears (`rg -n '<image>:'`): every `FROM` of one image
   in one file carries the same digest; the proxy overlay's nginx and the frontend and docs
   bases change in one commit; a new Redis reference in `docker-compose.yml` means the same
   new value for `OT_HELPER_IMAGE` in `scripts/lib/common.sh` and `opentranscribe.sh`; a new
   Postgres reference means the same value in the CI workflows.
3. Rewrite the golden compose output and check the diff holds only the image values:
   `backend/venv/bin/python backend/tests/unit/tooling/test_compose_config_golden.py --write`.
4. Bumping the Keycloak base changes the build context, so its compose tag changes too:
   `test_keycloak_image_tag_tracks_dockerfile.py` prints the new suffix.

A Git source fetched with `ADD` names its full commit in `--checksum`
(`frontend/Dockerfile.prod`); move it together with `FFMPEG_VERSION`, reading the commit with
`git ls-remote <repo> 'refs/tags/<tag>^{}'`.

## Checking the live docs site

The docs site is deployed by `.github/workflows/deploy-docs.yml` only on a push to master that touches
`docs-site/**` or `VERSION` (plus a daily schedule), so a deploy queued behind a GitHub Actions incident leaves
the site on the previous release with no failing check. As the last step of closing a release, run
`python3 scripts/guards/check-docs-live.py --wait-seconds 600 --use-gh`. It derives its expectations from the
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
same bytes" guarantee. Publishing happens only through `./scripts/release/release.sh`.
ARM64 legs use a remote builder over SSH (`scripts/build/setup-remote-builder.sh`), which
turns 2-3 hours of QEMU emulation into roughly 20 minutes of native build.
:::

### What gets published, and under what tags

Capability lives in the **repository** and is restated in the **tag**. Do not copy this
table into another file — `./scripts/build/docker-build-push.sh list-platforms` prints it, and
`80-publish.sh` derives its checks from that command rather than from any hardcoded
architecture list:

| Repository | Capability | Legs published | Index | `:latest` |
|---|---|---|---|---|
| `opentranscribe-backend` | `cuda` | `vX.Y.Z-cuda-amd64` | `vX.Y.Z` | digest-copy of index |
| `opentranscribe-backend-lite` | `cpu` | `vX.Y.Z-cpu-amd64`, `vX.Y.Z-cpu-arm64` | `vX.Y.Z` | digest-copy |
| `opentranscribe-engine` | `cuda` | `vX.Y.Z-cuda-amd64` | `vX.Y.Z` | digest-copy |
| `opentranscribe-frontend` | — | (no capability legs) | `vX.Y.Z` | digest-copy |
| `opentranscribe-docs` | — | (no capability legs) | `vX.Y.Z` | digest-copy |

`vX.Y.Z-cuda-arm64` is **reserved in the grammar but not built**: there is no aarch64 CUDA
torch wheel at the pinned version, `onnxruntime-gpu` publishes no aarch64 wheels at all, and
the engine ships no CUDA arm64 build. So the full image is **amd64-only**, and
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

Signing the published images, Release signing key: see [Signing images and the release key](./release-signing.md).

## Before you start

Cutting a release is not the place to discover a regression. Run
`./scripts/test/test-matrix.sh pre-release` on the branch first. It runs only the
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
  with `./scripts/build/setup-remote-builder.sh --host <user>@<current-ip>` (or
  `docker context update remote-arm64 --docker host=ssh://<user>@<current-ip>`) and
  confirm `docker buildx ls` shows the node `running`.
- **Model fixtures**: `./scripts/release-tests/provision-test-media.sh` derives
  two short real-speech clips from an asset already in the repo. The scenarios
  assert a **non-empty** transcript, so a silent or synthetic fixture fails for a
  reason unrelated to the release.

## Remote ARM64 builder

Configure your Mac Studio (or other ARM64 machine) as a remote builder for **10-20x faster ARM64 Docker builds** using native compilation instead of QEMU emulation.

### Why Use This?

Building multi-platform Docker images on x86_64 (Ubuntu/Intel) uses QEMU emulation for ARM64 builds, which is **extremely slow**:
- **Without remote builder**: ARM64 builds take 2-3 hours (QEMU emulation)
- **With remote builder**: ARM64 builds take 8-15 minutes (native Mac Studio)

### How It Works

1. **Ubuntu server** orchestrates the build and handles AMD64 compilation
2. **Mac Studio** handles ARM64 compilation natively via SSH
3. **Docker Buildx** automatically distributes platform-specific work
4. Both platforms build **in parallel** and combine into a single multi-arch image
5. Push to Docker Hub happens from Ubuntu server

### Prerequisites

**Remote machine (Mac Studio):**
- Docker Desktop installed and running
- SSH access configured from Ubuntu server
- SSH key-based authentication (recommended)
- Both machines on the same network

**Ubuntu server:**
- SSH client installed
- Docker with buildx support
- Ability to connect to Mac Studio via SSH

### Quick Start

```bash
# 1. Test SSH connection to your Mac Studio first
ssh user@mac-studio.local "echo 'Connection OK'"

# 2. Run interactive setup
./scripts/build/setup-remote-builder.sh setup

# 3. Test the configuration
./scripts/build/setup-remote-builder.sh test

# 4. Use with docker-build-push.sh
USE_REMOTE_BUILDER=true ./scripts/build/docker-build-push.sh
```

### Commands

```bash
# Interactive setup (recommended)
./scripts/build/setup-remote-builder.sh setup

# Setup with specific host
./scripts/build/setup-remote-builder.sh setup --host user@192.168.1.100

# Test connectivity and build capability
./scripts/build/setup-remote-builder.sh test

# Check current configuration
./scripts/build/setup-remote-builder.sh status

# Remove remote builder configuration
./scripts/build/setup-remote-builder.sh remove

# Get help
./scripts/build/setup-remote-builder.sh help
```

### Setup Process

The interactive setup will:

1. **Prompt for remote host** (e.g., `user@mac-studio.local` or `user@192.168.1.100`)
2. **Test SSH connectivity** to ensure access is working
3. **Verify Docker** is running on the remote machine
4. **Check platform** to confirm ARM64 architecture
5. **Create Docker context** for remote connection
6. **Create multi-node buildx builder**:
   - Node 1 (local): `linux/amd64` builds
   - Node 2 (remote): `linux/arm64` builds
7. **Bootstrap the builder** (starts build containers on both nodes)

### SSH Setup (One-Time)

If you haven't set up SSH key-based authentication:

```bash
# On Ubuntu server, generate SSH key if needed
ssh-keygen -t ed25519 -C "buildx-remote"

# Copy public key to Mac Studio
ssh-copy-id user@mac-studio.local

# Test connection (should not prompt for password)
ssh user@mac-studio.local "echo 'SSH key auth working'"
```

### Using the Remote Builder

Once configured, use the remote builder with `build/docker-build-push.sh`:

```bash
# Enable remote builder
export USE_REMOTE_BUILDER=true

# Build and push (uses Mac Studio for ARM64)
./scripts/build/docker-build-push.sh

# Build specific component
./scripts/build/docker-build-push.sh backend

# Disable remote builder (use QEMU emulation)
export USE_REMOTE_BUILDER=false
./scripts/build/docker-build-push.sh
```

### Build Process Flow

```text
Ubuntu Server (AMD64)
├─ Sends build context to both builders via SSH
├─ Local builder: Compiles linux/amd64 natively (8-15 min)
└─ Remote builder (Mac Studio): Compiles linux/arm64 natively (8-15 min)
    └─ SSH connection to Mac Studio
        └─ Docker builds ARM64 image natively

Both images combined → Multi-arch manifest → Push to Docker Hub
Total time: ~15-30 min (parallel builds)
```

### Performance Comparison

| Build Method | Multi-arch backend build time (historical estimate; only `lite` and the web images still build arm64) | Speedup |
|-------------|-------------------|---------|
| QEMU emulation (without remote builder) | 2-3 hours | Baseline |
| Native ARM64 (with remote builder) | 15-30 minutes | **10-20x faster** |

### Verification

After setup, verify the configuration:

```bash
# Check builder nodes
./scripts/build/setup-remote-builder.sh status

# Output should show:
# Name:   opentranscribe-multiarch
# Nodes:
# - Node 1: local (linux/amd64)
# - Node 2: remote-arm64 (linux/arm64)

# Test a build
./scripts/build/setup-remote-builder.sh test
```

### Troubleshooting

**"Cannot connect via SSH"**
- Ensure SSH is enabled on Mac Studio
- Verify network connectivity: `ping mac-studio.local`
- Test SSH manually: `ssh user@mac-studio.local "echo test"`
- Set up SSH key authentication: `ssh-copy-id user@mac-studio.local`

**"Docker is not accessible on remote machine"**
- Ensure Docker Desktop is running on Mac Studio
- Verify Docker works locally on Mac Studio: `docker ps`

**"Remote machine is not ARM64"**
- Check architecture on Mac Studio: `uname -m` (should show `arm64`)
- The script will still work but won't provide the speed benefit

**Build fails with "failed to ping builder"**
- The remote builder may be sleeping. Restart builder:
  ```bash
  docker buildx inspect opentranscribe-multiarch --bootstrap
  ```

**"Unknown platform" errors**
- Ensure both machines have buildx support:
  ```bash
  docker buildx version
  ```

### Advanced Configuration

**Custom builder name:**
```bash
./scripts/build/setup-remote-builder.sh setup --name my-builder
USE_REMOTE_BUILDER=true REMOTE_BUILDER_NAME=my-builder ./scripts/build/docker-build-push.sh
```

### Cleanup

To remove the remote builder configuration:

```bash
# Remove builder and context
./scripts/build/setup-remote-builder.sh remove

# Manually remove if needed
docker buildx rm opentranscribe-multiarch
docker context rm remote-arm64
```

### Related Documentation

- [Docker Buildx documentation](https://docs.docker.com/buildx/working-with-buildx/)
- [docker-build-push.sh](#building-and-pushing-images-by-hand) - Main build script

---

## Building and pushing images by hand

Builds the production images and pushes them to Docker Hub from your machine. **For a release use
`./scripts/release/release.sh` instead** (see `scripts/CLAUDE.md` and
`docs-site/docs/developer-guide/releasing.md`); it drives this script through its `build` and
`publish` stages. `.github/workflows/docker-publish.yml` is retired, so GitHub Actions does not
publish images.

**Warning:** every path except `BUILD_MODE=local` ends in `buildx --push`. `:vX.Y.Z` (and
`:latest`, unless `PUSH_LATEST=false`) reach Docker Hub when the build finishes.

### Prerequisites

1. **Docker with buildx support**
2. **Docker Hub account** logged in:
   ```bash
   docker login
   ```

### Usage

```bash
./scripts/build/docker-build-push.sh [target]
```

| Target | Builds |
|--------|--------|
| `all` (default) | backend, lite, frontend, docs |
| `backend` | full/CUDA backend (`opentranscribe-backend`) |
| `lite` | CPU backend (`opentranscribe-backend-lite`) |
| `frontend` / `docs` | frontend / docs image |
| `auto` | only components whose files changed in git (a `backend` change builds backend and lite) |
| `scan` | security scan only (pulls the published images; no build) |
| `cleanup` | delete old partial version tags (`vX`, `vX.X`) from Docker Hub |
| `list-platforms` | print `component<TAB>capability<TAB>platforms` and exit (needs no Docker) |
| `help` | usage |

#### Environment Variables

```bash
# Version: VERSION env var, else the repo-root VERSION file, else v0.0.0 (a "v" is added if missing)
VERSION=v1.2.3 ./scripts/build/docker-build-push.sh all

# Use the remote ARM64 builder (10-20x faster than QEMU for arm64 legs)
USE_REMOTE_BUILDER=true ./scripts/build/docker-build-push.sh

# Different Docker Hub namespace
DOCKERHUB_USERNAME=myusername ./scripts/build/docker-build-push.sh

# PLATFORMS is an explicit OVERRIDE, not a default: unset, each component builds only the
# platforms it declares (./scripts/build/docker-build-push.sh list-platforms)
PLATFORMS=linux/amd64 ./scripts/build/docker-build-push.sh backend

# Build without cache (default false here; build-all.sh defaults it to true)
NO_CACHE=true ./scripts/build/docker-build-push.sh

# Skip security scanning for faster iteration
SKIP_SECURITY_SCAN=true ./scripts/build/docker-build-push.sh
```

Other variables (see `./scripts/build/docker-build-push.sh help` for the authoritative list):
`BUILD_MODE=local` (host-arch only, `--load`, pushes nothing), `PUSH_LATEST=false`,
`BUILD_CACHE_REGISTRY`, `DRY_RUN=true` (print the buildx invocations and exit),
`REMOTE_BUILDER_NAME`, `FAIL_ON_SECURITY_ISSUES`, `FAIL_ON_FIXABLE_HIGH`, `PUSH_SECURITY_REPORTS=true`
(git-commits and pushes `security/reports/` to the current branch).

### Image Tagging Strategy

Capability lives in the repository (`opentranscribe-backend` is CUDA,
`opentranscribe-backend-lite` is CPU) and is restated in the tag (issue #680):

- `vX.Y.Z-<cap>-<arch>` legs, for example `vX.Y.Z-cuda-amd64`, `vX.Y.Z-cpu-amd64`, `vX.Y.Z-cpu-arm64`
- `vX.Y.Z`: a multi-arch index assembled from that repository's own legs
- `latest`: a digest copy of the index
- `frontend` and `docs` carry no capability and get a single multi-platform `vX.Y.Z` / `latest`
- a `dev-<git-sha>` VERSION builds a throwaway tag and never moves `latest`

Ask the script for the platform set rather than copying it: `./scripts/build/docker-build-push.sh list-platforms`.

### Features

- Per-component platform table and capability legs
- Smart change detection (`auto`)
- Automatic Docker Hub login check
- Buildx builder management (reuses `opentranscribe-builder`, or `opentranscribe-multiarch` with `USE_REMOTE_BUILDER=true`)
- Security scanning of every built leg (Hadolint, Dockle, Trivy, Grype, Syft) into `./security/reports/`

### Build Times

arm64 legs under QEMU emulation take hours; with the [remote ARM64 builder](#remote-arm64-builder)
they build natively in minutes. These figures vary a lot by host; the script's own `--help` and the
[Performance Comparison](#performance-comparison) above are the reference.

### Tips for Faster Builds

1. **Use the remote ARM64 builder for any arm64 leg (today: `lite`, `frontend`, `docs`):**
   ```bash
   ./scripts/build/setup-remote-builder.sh setup     # one-time
   USE_REMOTE_BUILDER=true ./scripts/build/docker-build-push.sh
   ```
2. **Build a single platform for testing:** `PLATFORMS=linux/amd64 ./scripts/build/docker-build-push.sh backend`
3. **Use `auto` during development:** `./scripts/build/docker-build-push.sh auto`
4. **Build only what you need:** `./scripts/build/docker-build-push.sh frontend`
5. **Skip security scanning during iteration:** `SKIP_SECURITY_SCAN=true ./scripts/build/docker-build-push.sh backend`
6. **Build without publishing:** `BUILD_MODE=local ./scripts/build/docker-build-push.sh backend`

### Troubleshooting

**Error: "Cannot connect to Docker daemon"**
```bash
sudo systemctl start docker  # Linux
# or open Docker Desktop on Mac/Windows
```

**Error: "Remote builder 'opentranscribe-multiarch' not found"**
```bash
./scripts/build/setup-remote-builder.sh setup
# or unset USE_REMOTE_BUILDER to use QEMU emulation
```

**Error: "denied: requested access to resource is denied"**
```bash
docker login
```

**Build is very slow (arm64 taking hours)**
```bash
USE_REMOTE_BUILDER=true ./scripts/build/docker-build-push.sh      # recommended
PLATFORMS=linux/amd64 ./scripts/build/docker-build-push.sh backend  # single platform
```

### Pulling Images

```bash
docker pull davidamacey/opentranscribe-backend:latest
docker pull davidamacey/opentranscribe-backend-lite:latest
docker pull davidamacey/opentranscribe-frontend:latest

# A specific release
docker pull davidamacey/opentranscribe-backend:vX.Y.Z
```

### Related Files

- `scripts/build/docker-build-push.sh` - Main build script
- `scripts/security/security-scan.sh` - Scanner behind the post-build scan; `list-components` / `list-repos` print its component table
- `backend/Dockerfile.prod` - Backend (CUDA) production Dockerfile
- `backend/Dockerfile.lite` - Backend (CPU) production Dockerfile
- `frontend/Dockerfile.prod` - Frontend production Dockerfile
- `scripts/release/release.sh` - The release pipeline that normally drives this script

---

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
| `scripts/release/release.sh` | The orchestrator — arg parsing, ledger, dispatch |
| `scripts/release/NN-<stage>.sh` | One file per stage; each runnable on its own |
| `scripts/release/release-criteria.yaml` | Gate definitions, read by the script **and** CI |
| `scripts/release/sign-artifacts.sh`, `signing-keys.sh`, `signing-lib.sh` | Release signing: sign the file list, manage the embedded keyring |
| `scripts/lib/release-verify.sh` | The verifier (pinned by SHA-256 and loaded by `opentranscribe.sh`, embedded verbatim in `setup-opentranscribe.sh`) |
| `scripts/release-tests/` | The four rehearsal scenarios + `lib/guardrails.sh` |
| `scripts/release-tests/selftest-cleanup.sh` | Numbered cases over the harness's own destructive paths; prints a pass/fail tally — **run after any `guardrails.sh` change** |
