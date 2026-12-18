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

`./scripts/release/release.sh explain <stage>` prints what a stage does and whether it is reversible; the
gates are in `scripts/release/release-criteria.yaml` and the knobs in each `NN-<stage>.sh` header.

| Stage | Does | Leaves this machine? |
|---|---|---|
| `preflight` | Version agreement, clean worktree, remote ARM64 builder reachable, scanners, `HUGGINGFACE_TOKEN`, model fixtures, disk, deployment matrix, CHANGELOG section | no |
| `bump` | Writes the version sources, promotes `[Unreleased]`, refreshes the roadmap snapshot, commits `chore(release): bump version to X.Y.Z` | no |
| `verify` | Fast gate: consistency, deployment matrix, manifest, structural tests, docs build, visual-baseline freshness, dependency audit | no |
| `build` | Local images only (pushes nothing). `BUILD_TIME` and `SOURCE_DATE_EPOCH` come from the commit, so one commit builds to one set of image IDs. Writes `legs.tsv` (leg tag to image ID) and reuses it on a re-run at the same clean HEAD (`RELEASE_BUILD_FORCE=1` rebuilds) | no |
| `test` | `run-dev-tests.sh --backend-only --e2e-smoke` on its own `--fresh` stack (`rel-<version>`, port offset 400, never the dev stack) running the legs `build` made; exit 3 when `legs.tsv` is missing. Records every running image ID (`tested-images.tsv`) and requires the backend and `ot-engine` IDs to equal the host-arch legs | no |
| `scan` | Trivy and Grype on the locally built images plus `check-image-hygiene.sh` on every leg. Reports stay in `.release/<version>/scan-reports/`; only `finish` copies them into `security/reports/` | no |
| `rehearse` | Cold-cache model download, then the fresh-install, upgrade and lite scenarios ([details](./release-rehearsals.md)); needs the live stack stopped (it can stop and restore it, with approval) | no |
| `tag` | Refuses unless `test`/`build`/`scan`/`rehearse` are `done` or `overridden` at HEAD, or at an ancestor with only evidence-neutral paths changed since (`evidence_neutral_paths` in the criteria file). Then `shipped-images-equal-tested`, annotated tag and push, and cuts or fast-forwards `release/<major>.<minor>` (never forced) | **yes** |
| `publish` | Pushes the already-built legs and assembles the `vX.Y.Z` indexes (no rebuild, no re-scan). Refuses unless it can [sign](./release-signing.md#signing-the-published-images); signs each index by digest and attaches the SBOM | **yes** |
| `smoke` | Installs from Docker Hub, runs `cosign verify` on every index against the committed key, checks each image's capability and architecture; needs the live stack stopped | no |
| `promote` | Moves `:latest` by digest; refuses to move it backwards or onto an index that does not verify | **yes** |
| `finish` | GitHub release and assets | **yes** |

### Ordering rules that must not be reordered

- **`build` then `scan` then `rehearse` then `publish`.** The bytes that reach Docker Hub are the ones
  `build` produced and `scan`/`rehearse` validated. `publish` refuses (exit 1, naming the leg, before any
  push) when a leg's ID no longer matches `legs.tsv`. A rebuild after `scan`/`rehearse` needs a fresh
  `scan`/`rehearse`. `:latest` moves only in `promote`, by `imagetools create`, so `:latest` and `:vX.Y.Z`
  are provably the same bytes.
- **`tag` before `publish`**, so CI validates the metadata while the 13.8 GB build runs.
- **`promote` and `finish` last.** The installer resolves "latest" from the GitHub Release, so no window may
  exist where it names a version whose images do not exist yet.
- **The release branch is cut at `tag`, from the tag it just pushed, never from `master`.** `70-tag.sh`
  derives `release/<major>.<minor>` (`v0.5.1` gives `release/0.5`) and asserts the tag is an ancestor of
  `origin/release/...`, asking origin, not the local ref.
- **`promote` refuses to move `:latest` backwards.** An older version is a pass, not a failure; see
  [Cutting a patch release](#cutting-a-patch-release).

## Rehearsing an unpushed commit

The scenarios download the `release-manifest.txt` files from the pushed branch, so the default mode needs
the branch pushed and equal to HEAD. `RELEASE_REHEARSE_SOURCE=local ./scripts/release/release.sh rehearse X.Y.Z`
serves the local commit instead (`scripts/release/rehearse-local-source.sh`): it refuses uncommitted tracked
changes, serves `git archive HEAD` over TLS on a free `127.0.0.1` port, signs the file list with a throwaway key
(never the release key) and swaps only that key into the installer copy. Scenarios A and C then take the
`--version` path with the signature and hash checks on and no `--allow-unsigned`. Use `origin` for the real
release run; the published key's half is `finish`'s `signed-install-verified`.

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

The `test` stage runs the dev gate on its own isolated `--fresh` stack, never the dev stack or live data
(override with `RELEASE_TEST_FRESH_NAME`, `RELEASE_TEST_PORT_OFFSET`; `RELEASE_TEST_KEEP=1` keeps it). Its
preflight exits 3 with the reason when another release or test run or `otfresh-*` stack is running, the data
volumes are not tmpfs, or the load is over `RELEASE_TEST_MAX_LOAD`. Closing a release (git, docker, scratch,
records) is `scripts/release/release-tidy.sh`: it lists by default and acts only with `--yes`, and it keeps the
newest rehearsal run folder per kind. The runs folder is `<main checkout>/.test-runs` (`OT_TEST_RUNS_DIR`),
on the same filesystem as `models/` so the model cache hard-links.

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

`publish` first proves it is pushing the validated bytes: every declared leg must match `legs.tsv`
(`built-legs-match-ledger`, checked before any push), each pushed leg is read back from the registry
(`registry-digest-matches-pushed`), and its config digest must equal the built image ID
(`registry-leg-matches-built-image`; the image config is the identity that survives a classic-store push).
Then it checks structure: each leg tag declares exactly one platform; each index declares exactly the
declared set (an extra platform fails too); and legs of the same capability agree on layer count and size
(ratio 1.25, or 2.00 for the full image), never across capabilities.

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

arm64 legs build natively on an ARM64 machine on the LAN (a Mac Studio here) instead of under QEMU,
which turns hours into minutes. The orchestrator builds the amd64 legs locally, buildx sends the arm64
legs over SSH, and both land in one multi-arch index. Only `lite`, `frontend` and `docs` still build arm64.

```bash
./scripts/build/setup-remote-builder.sh setup     # one-time; --host <user>@<ip>, --name <builder>
./scripts/build/setup-remote-builder.sh test      # connectivity and build check
./scripts/build/setup-remote-builder.sh remove    # drop the builder and the `remote-arm64` context
USE_REMOTE_BUILDER=true ./scripts/build/docker-build-push.sh lite
```

`setup-remote-builder.sh --help` lists every command and option. Needs Docker running on the remote,
key-based SSH from this host, and `uname -m` printing `arm64` there. "Failed to ping builder" usually
means the remote is asleep: `docker buildx inspect opentranscribe-multiarch --bootstrap`. Unset
`USE_REMOTE_BUILDER` to fall back to QEMU.

## Building and pushing images by hand

**For a release use `./scripts/release/release.sh`**; it drives `scripts/build/docker-build-push.sh`
through its `build` and `publish` stages. `.github/workflows/docker-publish.yml` is retired, so GitHub
Actions does not publish images. Every path except `BUILD_MODE=local` ends in `buildx --push`:
`:vX.Y.Z` (and `:latest`, unless `PUSH_LATEST=false`) reach Docker Hub when the build finishes.

```bash
./scripts/build/docker-build-push.sh [backend|lite|frontend|docs|engine|all|auto|scan|cleanup|list-platforms]
PLATFORMS=linux/amd64 ./scripts/build/docker-build-push.sh backend   # explicit override
BUILD_MODE=local ./scripts/build/docker-build-push.sh backend        # host arch, --load, pushes nothing
DRY_RUN=true ./scripts/build/docker-build-push.sh all                # print the buildx calls
SKIP_SECURITY_SCAN=true ./scripts/build/docker-build-push.sh backend # while iterating
```

`./scripts/build/docker-build-push.sh help` is the authoritative list of variables (`VERSION`,
`DOCKERHUB_USERNAME`, `PLATFORMS`, `USE_REMOTE_BUILDER`, `PUSH_LATEST`, `BUILD_CACHE_REGISTRY`,
`FAIL_ON_SECURITY_ISSUES`, `FAIL_ON_FIXABLE_HIGH`, `PUSH_SECURITY_REPORTS`). Run `docker login` first.
A `dev-<git-sha>` `VERSION` builds a throwaway tag and never moves `latest`. Every built leg is scanned
(Hadolint, Dockle, Trivy, Grype, Syft) into `./security/reports/`. Tags and platforms are the table in
"What gets published, and under what tags" above.

### Related files

- `scripts/build/docker-build-push.sh`, `scripts/build/setup-remote-builder.sh`, `scripts/security/security-scan.sh` (`list-components` / `list-repos`)
- `backend/Dockerfile.prod` (CUDA and lite are two targets), `frontend/Dockerfile.prod`
- `scripts/release/release.sh`, the pipeline that normally drives them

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
