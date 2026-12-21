---
title: "Release rehearsal scenarios"
description: "Release rehearsal scenarios"
---

Part of [Releasing](./releasing.md).

## The rehearsal scenarios

Six scenarios run under `rehearse`: **D** the model downloader from a cold cache
(`test-cold-model-download.sh`), **A** fresh install (once per footprint), **B** upgrade from each
published source release (`test-upgrade.sh --list-sources`), **C** the lite (CPU-only, mocked cloud
ASR and LLM) deployment (`test-lite-mode.sh`), **O** the offline package installed with no network
(`test-offline-install.sh`) and **H**, the Helm chart on throwaway k3d clusters
(`deploy/helm/tests/install-cpu.sh`, then `install-gpu.sh` on the GPU named by `OT_HELM_GPU_UUID`).
A and B rehearse the same `./opentranscribe.sh` path a real operator runs; see
[Upgrading](../operations/upgrading.md) for the operator-facing failure-recovery guidance this
rehearsal is meant to keep accurate.

How the scenarios run side by side, and why every pre-publish rehearsal installs only from this
host's images and models: [Parallel rehearsal and local assets](./release-rehearsal-parallel.md).

```bash
./scripts/release-tests/test-cold-model-download.sh   # D: no stack needed, binds nothing
./opentr.sh stop            # required for the stock chain; see below
./scripts/release-tests/test-fresh-install.sh
./scripts/release-tests/test-upgrade.sh
./scripts/release-tests/test-lite-mode.sh
./scripts/release-tests/test-offline-install.sh --build --yes   # O: needs OFFLINE_MODEL_CACHE_SOURCE
```

### Scenario C's demo leg (`lite-demo-overlay`)

After its feature checks, Scenario C starts the public-demo overlay (`deploy/compose/docker-compose.demo.yml`,
layered last) on the lite stack's own images: `up -d --no-build --pull never`, so nothing is
rebuilt or pulled. It asserts the frontend and backend are healthy, the backend health endpoint answers 200 through
the frontend, and a write is refused with `demo_read_only`. This is its own blocking criterion,
`lite-demo-overlay`, so a red demo names itself instead of failing `lite-mode`. It proves what no
other step does, that the overlay starts and serves on shipped bytes: the static
`test_nginx_upstreams_exist_in_every_mode.py` reads configs, and only a start caught the demo
frontend crash-looping on a Flower upstream scaled to 0. A run that wrote no verdict is
`not-measured`, never a pass.

### Scenario O: the offline package with no network (`offline-install`)

Scenario O builds the offline package from a provisioned model cache (D's, or `OFFLINE_MODEL_CACHE_SOURCE`;
neither means `not-measured`), runs its installer in a `--network none` helper container, starts the stack on
an `internal: true` network and uploads one short file. It fails on any image pull the daemon records, any
loaded image id that differs from the package's, and a failed upload, COMPLETED or search check. Isolation:
namespace `ot-reltest-o`, port block `rh-o`, label `com.opentranscribe.release-test=offline-install`, no GPU
unless `OT_OFFLINE_USE_GPU=true`. Teardown selects by that label and the ownership stamp, never runs
`docker rmi`, and removes the root-owned install directory from inside a helper, never with a host `rm`.

### Scenario D: model provisioning from an empty cache

v0.6.0 shipped a `scripts/ops/download-models.py` whose `pyannote` group exits 1 from an empty cache
on every host, CPU and GPU alike. A, B and C all passed, for two independent reasons. They install
with `OPENTRANSCRIBE_UNATTENDED=1`, and `setup-opentranscribe.sh`'s `download_ai_models` returns at
its first line under that flag; and each then seeds its model cache from a warm shared copy. The
one command an interactive installer runs straight after install had never executed under any
gate. Provisioning is engine-only in v0.7.0 (`scripts/ops/download-models.sh` runs `ot-engine models
pull | convert | export-whisper | verify` for every set of `engine/models/manifest.toml` a default
install provisions (not the `optional` or licensed ones unless `OT_ENGINE_OPTIONAL_SETS` names
them), then fetches the NLTK corpora), and the same hole would reopen if nothing ran it from an
empty cache.

Scenario D runs this checkout's `download-models.sh` the way an installed user gets it, once,
against one empty cache, with the images under test (`davidamacey/opentranscribe-backend:<VERSION>`
and `davidamacey/opentranscribe-engine:<VERSION>`, provenance checked exactly as Scenario A checks
it), **CPU-only** (no `--gpus`, `NVIDIA_VISIBLE_DEVICES=void`). Every `docker run` the script makes
goes through a shim that labels the container, so a deadline stops exactly those.

| Criterion | Passes when |
|---|---|
| `cold-cache-model-download` | the script exits 0 and logs no `[ERROR]` line |
| `cold-cache-weights-present` | an independent check of the cache finds every pulled file at its pinned size, the converted GLiNER-PII safetensors, the exported native Whisper layout, a marker entry per set at the pinned revision, and the punkt_tab data (the engine's own `verify` is its own opinion of itself) |

A run on an image not shown to be the code under test (`DOWNLOADER_IMAGE=`, `OT_ENGINE_IMAGE=`,
`DOWNLOADER_SH=` or `OT_RELEASE_TEST_ALLOW_STALE_IMAGE=`) is **not-measured**, never a pass. A
failure on such an image is still reported as a failure.

Further guarantees:

- **The root must be empty.** A reused `TEST_ROOT` (or a caller's `COLD_CACHE_ROOT`) is refused
  as not-measured, so warm models or an old `groups/provision.row` can never stand in for a cold run.
- **Every run is bounded:** `OT_COLD_CACHE_PROVISION_TIMEOUT_S` (default 3600 s),
  and `OT_COLD_CACHE_DEADLINE_S` (5400 s for the run). A deadline records rc 124 (fail) or leaves the run missing (not-measured), stops
  the labelled containers with `docker stop`, and never produces a pass.
- **A run that exits 0 but logged `[ERROR]` lines fails.**
- **The script's provenance is recorded** (`git hash-object` of the script and the manifest), and an
  uncommitted downloader or manifest is unverified.
- **D runs before the live stack is stopped** (after the stop is approved), so its minutes
  are not downtime. Under `release.sh run` it starts earlier still, beside `scan` (see
  [How `run` schedules the stages](./release-run-details.md#how-run-schedules-the-stages)). Its multi-GB cache is removed once Scenario A has seeded (and from the exit
  trap), using the image under test by image ID; `REPORT.md` and the TSVs are kept.
- **CPU only.** The engine's GPU paths are not covered here.

When D passes both criteria, `rehearse` exports `OT_COLD_CACHE_SEED` and Scenario A seeds its model
cache from D's output instead of the warm shared cache, so A runs on models the shipped
downloader fetched. When D fails, A falls back to the shared cache and still measures the install
on its own. Lite (C) is not seeded from D.
Evidence lands in `TEST_ROOT` (`groups.tsv`, `artifacts.tsv`, `groups/provision.log`,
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

Overrides: `FROM_VERSION` (singular) pins exactly one hop and disables the dispatcher; `TO_VERSION`
overrides the target; `FROM_VERSIONS` (plural, space-separated) REPLACES the derived set and still runs
once per listed source. The derivation runs on its own and keeps the **oldest supported** upgrade path
exercised as auto-detection moves FROM forward (see the admonition above).

:::warning[The live stack must be stopped]
The scenarios run under the installer's stock container names and ports
5173-5180 **by design**, so they exercise exactly what a real user gets. They
cannot run alongside a live deployment. `./scripts/release/release.sh rehearse` will stop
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

`rehearse` asks those questions once, before Scenario D: see
[Residue is refused before Scenario D](./release-rehearsal-cleanup.md#residue-is-refused-before-scenario-d).

For a stack that runs *beside* the live one, use
`./opentr.sh start dev --fresh <name> --port-offset N` instead.
:::

:::tip[Non-interactive or backgrounded runs need `--yes`]
The `I UNDERSTAND` confirmation reads from a tty; without one it fails with `No such device or address`.
Pass `--yes` (the scripts also accept `--cleanup` and `--force`; `test-upgrade.sh` takes
`--no-rollback`/`--only-rollback`, see each `--help`). `65-rehearse.sh` passes `--yes` on every scenario.
:::

### What the upgrade scenario proves

An upgrade is not only a database check. The scenario asserts:

| Category | Assertion |
|---|---|
| Migration | Alembic head advanced, and equals the single head derived from the chain |
| Prior schema | The FROM release's head **measured** off the running stack equals the head **derived** from that release's own migration chain |
| Data integrity | Row counts, object ETags, per-file transcript prefixes, speakers |
| **Running version** | `/api/version` equals the version under test, and is not `"unknown"` |
| **API routes** | No `METHOD /path` present before the upgrade is missing after — route existence only, not field, parameter or type compatibility (that is `backend/openapi.json`, diffed per-PR in CI) |
| Search | The engine is ready with every model set `verified` before any upload, so embeddings are not silently skipped (a BM25-only fallback) |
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

The API-routes check proves no endpoint vanished between FROM and TO, not that one that remains
means the same: it diffs `METHOD /path` pairs, never shapes. That is `backend/openapi.json`, regenerated
by every schema-changing PR (`scripts/build/generate-openapi.py --write`) and checked by CI; its diff is
a reviewable record of what changed, not a breaking-change classifier.

Test media, cleanup, isolation, crash recovery and known limitations: [Release rehearsal cleanup and test media](./release-rehearsal-cleanup.md).
