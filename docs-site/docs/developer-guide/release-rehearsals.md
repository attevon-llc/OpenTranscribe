---
title: "Release rehearsal scenarios"
description: "Release rehearsal scenarios"
---

Part of [Releasing](./releasing.md).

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

After its feature checks, Scenario C starts the public-demo overlay (`deploy/compose/docker-compose.demo.yml`,
layered last) on the lite stack's own images: `up -d --no-build --pull never`, so nothing is
rebuilt or pulled. It asserts the frontend and backend are healthy, the backend health endpoint answers 200 through
the frontend, and a write is refused with `demo_read_only`. This is its own blocking criterion,
`lite-demo-overlay`, so a red demo names itself instead of failing `lite-mode`. It proves what no
other step does, that the overlay starts and serves on shipped bytes: the static
`test_nginx_upstreams_exist_in_every_mode.py` reads configs, and only a start caught the demo
frontend crash-looping on a Flower upstream scaled to 0. A run that wrote no verdict is
`not-measured`, never a pass.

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
driven through `./scripts/release/release.sh rehearse`.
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

The upgrade rehearsal's API-routes check proves no endpoint vanished between FROM and TO — it
says nothing about whether an endpoint that still exists still means the same thing. A response
field changing type, or disappearing, passes this check cleanly: it only ever diffs the set of
`METHOD /path` pairs, never their request/response shapes. That is what `backend/openapi.json`
is for — every PR that changes a schema must regenerate it (`backend/venv/bin/python
scripts/build/generate-openapi.py --write`), and CI's `OpenAPI snapshot is current` step fails the
build if a schema-affecting change lands without a matching regeneration. Read the diff on a
schema PR: it is a **reviewable record of what changed**, not a breaking-change classifier — it
does not tell you whether a change is safe, only that a human is being shown it.

### Test media

The scenarios read `TEST_MEDIA_DIR` (default
`${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-media`), sorted; the first two files are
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

#### Recovery from a crashed test run

If a previous run died after creating containers but before applying labels (rare — the safety harness applies labels via `cp_inject_labels` very early), you may have orphan resources. Find and remove them by **explicit name**, never by wildcard:

```bash
docker ps -a --filter name=^ot-reltest- --format '{{.Names}}'
docker volume ls --filter name=^ot_reltest_ --format '{{.Name}}'
```

Then `docker stop` / `docker rm` / `docker volume rm` each one individually after eyeballing it. The `--cleanup` flag only acts on labeled resources, so it won't help with orphans.

#### Edge cases & known limitations

See the dedicated section in the planning doc and the `Edge Cases & Mitigations` section comments in `test-upgrade.sh`. The short list:

- **GPU contention**: tests default to CPU. Pass `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=2` (or whichever slot is free) before invoking if you want GPU acceleration; without `PCI_BUS_ID` the index follows CUDA's `FASTEST_FIRST` order, not nvidia-smi's. Do not steal the GPU the live workers are using.
- **Disk space**: `lib/guardrails.sh` requires 80 GB free on the `$TEST_ROOT` partition and 10 GB on the docker root before it starts.
- **Docker Hub rate limits**: an unauthenticated pull is limited to 100/6h per IP. Login (`docker login`) if you're iterating. `ver_upgrade_sources`'s manifest *probes* are memoized (`OT_HUB_CACHE_DIR`, ~4 calls total for the default 2-series derivation) and shared across a multi-hop dispatch, but each hop still *pulls* its own FROM images — that cost is per hop, not memoized, so a multi-hop run against an unauthenticated IP is more likely to hit the limit than a single-hop one.
- **Test media**: the scenarios read `TEST_MEDIA_DIR` (default `${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-media`); `./scripts/release-tests/provision-test-media.sh` derives short real-speech clips from assets already in the repo: three audio clips and one 320 px video (`release-test-clip-v.mp4`). Fresh uploads two audio clips and the video, upgrade seeds two audio clips on the FROM release then uploads the unseen third plus the video on the upgraded stack, lite uploads its WAV and the video.
- **The Alembic migration chain is one-way, and the scenario refuses to run
  when FROM is not strictly older than TO** — that constraint is real and
  still holds. It used to be phrased as "Rollback is not supported", which
  conflated the migration chain with the separate backup/restore MECHANISM
  (`opentranscribe.sh backup`/`restore`, `opentranscribe.sh update --rollback`) — that
  mechanism **is** rehearsed, by `test-upgrade.sh`'s phases 13-17 (issue
  #598; the rehearsal itself stages `opentranscribe.sh` — the shipped production
  command — rather than `opentr.sh` since issue #613). What those phases prove:
  `opentranscribe.sh backup` and the shipped
  `pg_dump` recipe both restore an exact point-in-time database state
  (content digests, not just row counts), `update --rollback` puts the FROM
  image back and the FROM image serves the restored FROM database through
  its real API, and the documented recovery loop (roll back -> re-upgrade)
  completes cleanly. What it deliberately does NOT cover: backup
  `--encrypt` (unattended `gpg` needs a passphrase file the CLI does not
  support — filed as a follow-up), the in-app scheduled-backup system
  (`app/services/backup/backup_service.py` — a separate implementation, its own
  end-to-end restore rehearsal is a follow-up), and MinIO/OpenSearch restore
  (the DB restore does not touch either — asserted, not merely unclaimed).
  Flags: `--no-rollback` (or `ROLLBACK_REHEARSAL=0`) skips phases 13-17;
  `--only-rollback` resumes at phase 12 against an already-completed
  `TEST_ROOT` (run the full scenario first — it does not fabricate that
  state); `ROLLBACK_INJECT_FAULT=truncate|no-damage|stale-oracle`
  deliberately breaks one input of the tail so its own failure detection is
  exercised for real — see `test-upgrade.sh --help` and
  `selftest-rollback-fault-injection.sh` (a ~1-minute self-test against a
  throwaway isolated Postgres container, run it after any change to
  `lib/db-snapshot.sh`).
- **The Alembic head is derived, never recorded.** `expected-schemas.tsv` used to
  claim that role but was read by no script and never got its `v0.4.1` row.
  `lib/alembic-head.py` computes the single head from the `down_revision` graph —
  including for the FROM release, from that release's own worktree — and phase 10
  asserts measured-equals-derived. There is no table to keep up to date.

#### Isolation summary

The scenarios are isolated from live **data**, not from live **names or ports** — which is why the
live stack has to be down. The only columns that differ from a real user's deployment are the data
root and the cleanup label.

| Property | Live deployment | Scenario A | Scenario B |
|---|---|---|---|
| Compose project name | `transcribe-app` | `opentranscribe` (one-liner default) | `opentranscribe` (one-liner default) |
| Container prefix | `opentranscribe-` | `opentranscribe-` | `opentranscribe-` |
| Frontend port | 5173 | 5173 | 5173 |
| Backend port | 5174 | 5174 | 5174 |
| Postgres port | 5176 | 5176 | 5176 |
| Data root | `/mnt/nas/opentranscribe-minio`, `/mnt/nvm/opentranscribe/pg` | `$TEST_ROOT/install/.../data/` | `$TEST_ROOT/before/.../data/` then upgraded in place |
| Cleanup label namespace | none | `ot-reltest-fresh` | `ot-reltest-upgrade` |
| Label | none | `com.opentranscribe.release-test=fresh-install` | `com.opentranscribe.release-test=upgrade` |

Scenario C (`test-lite-mode.sh`) differs: it hand-builds the lite chain and sets
`COMPOSE_PROJECT_NAME` to its label namespace (`ot-reltest-lite`) rather than the one-liner's
`opentranscribe`, but it still binds the standard ports and `lib/guardrails.sh` still refuses to
start beside a live stack.

Every port is overridable (`FRONTEND_PORT`, `BACKEND_PORT`, `POSTGRES_PORT`, …) if you need to move
them, but the container names are not — they come from the installer being tested.

#### Secrets file

The scenarios read `scripts/release-tests/.env.test-secrets` (gitignored, so per checkout): this
checkout's file, else the main checkout's (`lib/test-secrets.sh`, through `git rev-parse
--git-common-dir`), so a worktree uses the operator's file without a copy. Nothing creates it; copy
`.env.test-secrets.example` and fill it in:

```bash
HUGGINGFACE_TOKEN=hf_xxxxxxxxxxxxxxxxxxxxxxxxxxxx   # Scenario B only (its FROM release's PyAnnote)
LLM_PROVIDER=                                       # optional
VLLM_BASE_URL=
VLLM_API_KEY=
VLLM_MODEL_NAME=
OPENAI_API_KEY=
OPENAI_MODEL_NAME=
```

The release under test needs no Hugging Face token: every engine model set is ungated, so Scenarios
A, C and D run without the file. Scenario B upgrades FROM v0.6.x and older, which load the gated
PyAnnote community-1 pipeline with the token; B and `preflight`'s `release-test-secrets` require it.
LLM keys are optional — AI-summary assertions are skipped when absent.

#### Future releases

Each future release follows the same flow. Only one file needs an edit:

**Nothing needs an edit.** Both scenarios discover their own versions:

- **TO** comes from the `VERSION` file. It cannot come from anywhere else: when
  the scenarios run, the new tag does not exist yet and the new images are not on
  Docker Hub.
- **FROM** is DERIVED as a **set** (issue #783), not a single tag: the newest
  git tag with published Docker Hub images from each of the last
  `OT_UPGRADE_SOURCE_MINORS` (default **2**) minor series strictly below TO —
  for v0.5.0, `{v0.4.1, v0.3.3}`. A tag with no images is not something a user
  could be running, so it is never a valid upgrade source. A patch TO
  collapses to a single hop (a patch adds no Alembic revisions, so a second
  hop would re-measure the identical chain at full price).

`test-upgrade.sh` **re-execs itself once per derived source**, tearing down
between hops so the next one can bind the stock names/ports the previous one
is still holding. Run `./test-upgrade.sh --list-sources` to see the set that
would be used without starting anything.

Overrides still work — `FROM_VERSION` (singular) pins exactly one hop and
skips the dispatcher; `TO_VERSION` overrides the target; `FROM_VERSIONS`
(plural, space-separated) REPLACES the derived set outright and still runs
once per listed source. `FROM_VERSIONS` is an override of the derivation —
the derivation itself is what keeps the oldest supported hop exercised as
auto-detection moves FROM forward; it needs no env var to "turn on".

`REQUIRE_PREVIOUS=1` turns "no published previous release" into a failure instead
of a skip; the release gate sets it, a first-ever release does not.

For pre-release testing on a feature branch:

```bash
TO_BRANCH=feat/whatever ./test-fresh-install.sh
```
