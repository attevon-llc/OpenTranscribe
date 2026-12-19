---
title: Release run details
description: How release.sh run schedules stages, the host-arch-only exception, the test stage, rehearsing an unpushed commit and cutting a patch release.
---

Companion to [Releasing](./releasing.md).

## Host-arch-only builds

When the remote arm64 builder is slow or unreachable, `./scripts/release/release.sh run X.Y.Z --host-arch-only`
(or `RELEASE_HOST_ARCH_ONLY=1`) builds, scans and rehearses only the legs for the host architecture so
the release test and rehearsal can run on the Linux images. It is a recorded exception, never a pass:
`preflight`'s `remote-builder`, `build`'s `every-declared-leg-built`, `scan`'s `every-arch-leg-scanned`
and `rehearse`'s `arm64-web-legs-run` record `not-measured` with a waiver (warn), and `build` writes
`.release/<version>/host-arch-only`. `publish` and `promote` refuse (exit 3) while that file exists.
Re-run `build` without the flag (it removes the file) to build every leg before publishing.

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

**What `test` does and does not cover.** `test` starts its fresh stack with `--local-images <version>`
(every start it causes, `run-dev-tests.sh`'s overlay start included, gets the same flags through
`OT_GATE_START_FLAGS`, read by `start_stack_or_die` in `scripts/lib/dev-test-overlays.sh`), so the
backend, Celery and engine containers run the shipped host-arch backend and engine legs: their OS
packages, Python packages and FFmpeg. It is still the dev chain: the checkout's backend source is
bind-mounted over the image and the frontend is the Vite dev server. Only `rehearse` runs the release
images the way a user installs them (the nginx frontend included), with a feature subset, and only
`smoke` runs what was pulled from Docker Hub (amd64 install; the lite arm64 probe runs over the remote
context).
`rehearse` also runs `nginx -t` in the frontend and docs arm64 legs on the arm64 host before anything is
pushed (criterion `arm64-web-legs-run`, blocking: with no reachable `remote-arm64` context it fails with a clear message and the recorded way past it is `--force-rehearse "reason"`).

## Reusing a stage that passed on the same content

`test`, `scan` and `rehearse` record the content key they passed on (`key=` in
`.release/<version>/steps/<stage>`). When the stage is asked to run again and its entry is
`status=done` with the same key, `release.sh` records `status=done` with `reused_from=<when it ran>`
and does not run it. The key (`scripts/pipeline/cache.py`) covers:

- the tree (`git rev-parse HEAD^{tree}`), so any content change runs the stage;
- every leg image ID in `legs.tsv`, so a reused `test` still describes the images `tag` compares;
- the stage command and the scripts that run it;
- the declared environment (`OT_*`, `RELEASE_*`, `SKIP` and the other families `cache.py` lists);
- the tool versions of the stage: Docker, Compose, the NVIDIA driver and GPUs, the backend venv and
  `node_modules`, and for `scan` the scanner versions and the UTC day, since advisories change daily.

The stage runs when the tree is dirty (untracked files included), `legs.tsv` is missing, the earlier
entry failed or was overridden, the rehearsal was waived by `--patch` (no key is recorded then), or
`--no-reuse` (`RELEASE_NO_REUSE=1`) is passed. When `rehearse` will be reused, `run` does not start the early Scenario D. `preflight` and `verify` are never reused: they read
state outside the tree (the signing keyring, the registry, test media). The rehearsal's key does not
cover the published images it upgrades from or the test media outside the tree; run
`release.sh rehearse <v> --no-reuse` when either changed.

## Running the test stage

The `test` stage runs the dev gate on its own isolated `--fresh` stack, never the dev stack or live data
(override with `RELEASE_TEST_FRESH_NAME`, `RELEASE_TEST_PORT_OFFSET`; `RELEASE_TEST_KEEP=1` keeps it). Its
preflight exits 3 with the reason when another release or test run or `otfresh-*` stack is running, the data
volumes are not tmpfs, or the load is over `RELEASE_TEST_MAX_LOAD`. Closing a release (git, docker, scratch,
records) is `scripts/release/release-tidy.sh`: it lists by default and acts only with `--yes`, and it keeps the
newest rehearsal run folder per kind. The runs folder is `<main checkout>/.test-runs` (`OT_TEST_RUNS_DIR`),
on the same filesystem as `models/` so the model cache hard-links.

`OT_TEST_SHARDS=2` or `4` runs the stage on that many fresh stacks at once: [Release test on several stacks](./release-test-shards.md).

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
never recorded](./releasing.md#version-facts-are-derived-never-recorded)). `release.sh`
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

## Before you start

Cutting a release is not the place to discover a regression. There are two ways to cover every
[matrix](full-test-matrix.md) leg once on one pinned commit `<sha>`; pick one, never both:

- **Beside `release.sh run`:** `./scripts/test/test-matrix.sh pre-release` runs only the legs no
  release stage runs (both hook tiers and the engine gates, the backend summary, route coverage,
  migrations, the chart static checks, GPU scaling, engine readiness, lite topology, PKI), then
  `release.sh run <v>` runs the rest (`verify`, `test` = leg 2a, `rehearse` = leg 3, `scan` = leg 4).
- **The gated round:** G0 is `test-matrix.sh 1 --expect-head <sha>` plus `release.sh build <v>` and
  `scan <v>`. Step R is then `test-matrix.sh 2 --expect-head <sha>` (2b, 2c and 2d on the dev stack,
  then leg 2a, which runs `release.sh test <v>` with the dev stack stopped: pass `--auto-stop-stack`)
  and `test-matrix.sh 3 --expect-head <sha> --yes`. **Not `all`:** it runs stages 1 to 4 in order, so
  after G0 it repeats both hook tiers (about 1.4 h of the round). Stage 4 is the scan G0 ran; on equal
  digests `scan` reuses its reports. **Not `pre-release`** either: next to the stage runs it repeats
  every leg it lists. Leg 2a records the `test` entry `tag` reads; legs 3 and 4 run the stage scripts
  and record nothing, so `release.sh rehearse` and `scan` still record theirs before `tag`.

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
