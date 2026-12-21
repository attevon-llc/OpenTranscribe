---
title: Releasing
description: The staged release orchestrator, its commands, exit codes, gate overrides and stage table. Schedules, patch releases and images are on their own pages.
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
| `--host-arch-only` | Build, scan and rehearse only the host-architecture (linux/amd64) legs (also `RELEASE_HOST_ARCH_ONLY=1`). See [Release run details](./release-run-details.md#host-arch-only-builds) |
| `--no-reuse` | Run `test`, `scan` and `rehearse` even when their ledger entry passed on the same content key (also `RELEASE_NO_REUSE=1`). See [Release run details](./release-run-details.md#reusing-a-stage-that-passed-on-the-same-content) |
| `--patch` | Verify the version delta is a patch and, if the diff allows, waive the rehearsal scenarios — see [Cutting a patch release](./release-run-details.md#cutting-a-patch-release) |

State lives in `.release/<version>/steps/` (gitignored) and records status,
operator, git SHA, when the stage started, how long it took (`started=`, `duration_s=`),
the content key a passing `test`, `scan` or `rehearse` ran on (`key=`), `reused_from=` for a stage
that was not run again because it passed on that key, and any override — so a release that dies at hour three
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


## Stages

`./scripts/release/release.sh explain <stage>` prints what a stage does and whether it is reversible; the
gates are in `scripts/release/release-criteria.yaml` and the knobs in each `NN-<stage>.sh` header.

| Stage | Does | Leaves this machine? |
|---|---|---|
| `preflight` | Version agreement, clean worktree, remote ARM64 builder reachable, scanners, `HUGGINGFACE_TOKEN`, model fixtures, disk, deployment matrix, CHANGELOG section | no |
| `bump` | Writes the version sources, promotes `[Unreleased]`, refreshes the roadmap snapshot, commits `chore(release): bump version to X.Y.Z` | no |
| `verify` | Fast gate: consistency, deployment matrix, manifest, structural tests, docs build, visual-baseline freshness, dependency audit | no |
| `build` | Local images only (pushes nothing). `BUILD_TIME` and `SOURCE_DATE_EPOCH` come from the commit, so one commit builds to one set of image IDs. Writes `legs.tsv` (leg tag to image ID) and reuses it on a re-run when the clean tree's content (`HEAD^{tree}`) is the one it was built from, at that commit or a descendant of it, untracked files counting as changes (`RELEASE_BUILD_FORCE=1` rebuilds) | no |
| `test` | Leg 2a of the test matrix, on its own `--fresh` stack (`rel-<version>`, port offset 400, never the dev stack) running the legs `build` made: the first-run wizard e2e, then `run-dev-tests.sh --backend-only --e2e-only --frontend-only --all-overlays --search-quality` (that is `--full`: the integration gate with every overlay and the search harness, the full e2e suite, release journeys included, and the frontend check), then `run-auth-e2e.sh --cleanup --skip-pki`; exit 3 when `legs.tsv` is missing. Records every running image ID (`tested-images.tsv`) and requires the backend and `ot-engine` IDs to equal the host-arch legs, before the gate and again after the auth run. `OT_TEST_SHARDS=2` or `4` runs the same work on that many fresh stacks at once, every test on exactly one ([details](release-test-shards.md)) | no |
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
  [Cutting a patch release](./release-run-details.md#cutting-a-patch-release).
- **The footprints page is published after a round, never during it.** Inside a pipeline run the
  rehearsal verdict keeps the measured rows in `.release/<version>/footprints.tsv` and prints the
  command that lands them on the page; a write to the checkout would fail the round. Run it after the
  round and commit the page (`docs-site/` changes do not stale the ledger for `tag`).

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


## Related

- [Release run details](./release-run-details.md): scheduling, the test stage, patch releases, preparation
- [Release images and CI](./release-images.md): pins, tags, the remote builder, what CI checks
- [Release rehearsal scenarios](./release-rehearsals.md) and [signing](./release-signing.md)
- [Upgrading](../operations/upgrading.md): what a user runs on their deployment
- [Testing](./testing.md) and the [full test matrix](./full-test-matrix.md): the suites the stages run
- Files: `scripts/release/release.sh` (orchestrator), `scripts/release/NN-<stage>.sh` (one per stage, each runnable alone),
  `scripts/release/release-criteria.yaml` (gates, read by the script and CI), `scripts/release-tests/` (rehearsal scenarios;
  run `selftest-cleanup.sh` after any `guardrails.sh` change)
