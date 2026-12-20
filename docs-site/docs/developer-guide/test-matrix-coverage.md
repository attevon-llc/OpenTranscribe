---
title: Test matrix coverage and scheduling
description: Which deployment modes the local test matrix really covers and where the gaps are, building once for the test wave, soak and release checks, and CI readiness.
---

Part of the [Full application test matrix](./full-test-matrix.md).

## Coverage stance at a glance

Read this table before assuming a mode is covered — several gaps below were only found because
someone assumed "the matrix covers it" without checking which stage actually asserts what. Each
gap-hunt pass on this repo has found new ones; treat this table as a living record, not a
finished checklist. "Real" means the leg drives the actual application path (upload, restore,
login) and asserts on outcome, not just that a command exited 0.

| Mode | Stage / leg | Coverage | Known gaps |
|---|---|---|---|
| Dev — baseline | Stage 2A | Real: upload, e2e, chat vs mock + real vLLM, all 3 auth IdPs | Leg 4 (real vLLM) is **not reproducible on a 12 GB GPU** — the default model does not fit at any documented setting ([#608](https://github.com/attevon-llc/OpenTranscribe/issues/608)); see Cycle 2A below for the numbers and the (unverified) `--enforce-eager` escape hatch |
| Dev — GPU scaling | Stage 2B | Real: N-worker topology, concurrent uploads, OOM check | [#609](https://github.com/attevon-llc/OpenTranscribe/issues/609): the Flower leg only proves the worker answered a `?refresh=1` broadcast, not that N workers are registered in the plain Flower workers-list snapshot — that endpoint is a one-shot cache taken at Flower's own process startup and is never refreshed on a timer, so an unrefreshed read can omit a healthy worker forever |
| Dev — engine | Stage 2C | Real: the engine (`ot-engine`, in every stack) is ready, every model set is verified, it has never restarted, and on a GPU profile its process holds device memory (`engine-smoke.sh`) | `engine-smoke.sh` exits `4` (NOT MEASURED) when no engine container is found or a GPU profile cannot be confirmed without `nvidia-smi`. `test-matrix.sh` exits its own `EXIT_NOT_MEASURED` (5) rather than 0 whenever any leg reported NOT MEASURED. `run-integration-tests.sh` runs the same script in its GPU phase and files ANY non-zero exit as a FAILURE: the engine is never optional, so there is no "not expected here" skip. This is readiness and placement, not output quality: diarization output quality is covered by the separate boundary regression tests (`backend/tests/integration/test_boundary_regression.py`), not here |
| Dev — lite/CPU | Stage 2D | **Topology-only** — proves no GPU worker/memory, uploads nothing | The pipeline itself (ASR/search/chat) is NOT exercised here — see the lite-mode rehearsal row below |
| Prod — model provisioning, cold cache | Stage 3, Scenario D (`test-cold-model-download.sh`, criteria `cold-cache-*`) | Real: this checkout's `download-models.sh` once, from an empty cache, CPU-only (no `--gpus`), with the backend and engine images under test (the engine's `models pull`, `convert`, `export-whisper` and `verify` for every set a default install provisions, plus the optional and licensed ones `OT_ENGINE_OPTIONAL_SETS` names, then the NLTK corpora); the cache checked on disk independently of exit codes (pinned sizes, the converted GLiNER-PII safetensors, the native Whisper export, a marker entry per set, the NLTK resources); nltk run on a `cp -al` copy must fail naming pathsec or leave a loadable corpus. A passing run becomes Scenario A's model cache | **Does not prove**: provisioning on a GPU host (the engine's pull, convert and export need no card); the installer's own prompts (`download_ai_models` is skipped under `OPENTRANSCRIBE_UNATTENDED=1`); a Hub outage or a rate limit (a failed pull is reported, not retried across runs) |
| Prod — fresh install | Stage 3 | Real: full install against a built image, model cache seeded from Scenario D's cold download when it passed (else the warm shared cache; `model-cache-source.txt` says which) | The installer's own `download_ai_models` is still skipped (`OPENTRANSCRIBE_UNATTENDED=1`); Scenario D is what runs the downloader |
| Prod — upgrade | Stage 3 | Real: version upgrade path | — |
| Prod — backup/restore/rollback | Stage 3 (`test-upgrade.sh` phases 06b, 12–17, [#598](https://github.com/attevon-llc/OpenTranscribe/issues/598)) — this leg now runs to completion across all 18 phases; two harness bugs that used to silently truncate it mid-run before ever reaching here are fixed ([#617](https://github.com/attevon-llc/OpenTranscribe/issues/617), [#618](https://github.com/attevon-llc/OpenTranscribe/issues/618)) | Real: `opentranscribe.sh backup`/`restore` (issue #613 — the shipped production command; the rehearsal staged `opentr.sh` for this until #613, which was itself an invalid bare-`docker-compose` invocation outside a repo clone) and `update --rollback`, damage injected via the real API, restore asserted by content digest (not row count). Scenario B phase 17c: backup --encrypt --passphrase-file leaves no plain dump, a wrong passphrase file restores nothing, and the right one restores the same content digest; the in-app scheduled backup, plain and with encryption on, restores to the same digest. | MinIO/OpenSearch restore is not touched by the DB restore path; phases 15/17's before/after digest comparisons can still race an async DB write settling after the harness's synchronization point — for the `speaker` table, gender-attribute writes are closed by waiting on `attributes_predicted_at IS NOT NULL` (#617's fix), and LLM speaker-suggestion writes are closed by waiting on no pending/in-progress `speaker_identification` Task row plus 3 consecutive stable digest polls (#620 item 5, a best-effort settle for any other writer, not a guarantee); `media_file` content and `system_settings.embedding_normalization_done` are closed the same best-effort way — `dbs_wait_for_media_file_settled`/`dbs_wait_for_system_settings_settled` wait for each table's content digest to stop moving before phase 06b's before-snapshot and the shipped-vs-wrapper backup diff, rather than tracking every individual writer by name ([#619](https://github.com/attevon-llc/OpenTranscribe/issues/619)) |
| Prod — lite-mode pipeline | Stage 3 (`test-lite-mode.sh`) | Real: full upload→ASR→search→chat against mocked cloud ASR + mocked LLM, no GPU/vendor key needed | Mock's per-request `?scenario=` override isn't reachable from `GladiaProvider` — the negative-path check restarts the mock container instead of driving it per-request |
| Prod — public-demo overlay on the lite images | Stage 3 (`test-lite-mode.sh`, phase 07d, criterion `lite-demo-overlay`) | Real: `deploy/compose/docker-compose.demo.yml` started on the lite stack's own images (no rebuild, no pull); frontend and backend healthy, the backend health endpoint answering 200 through the frontend proxy, a write refused with `demo_read_only` | Reads no seeded demo data and does not run the reset script; the static nginx-upstream test still covers every other mode |
| Prod — v0.6.0 feature checks | Stage 3, all three scenarios (`lib/feature-checks.sh`; fresh-install phase 07, upgrade phase 11b, lite phase 07b) | Real, through the API and the stack's own Postgres: alembic head and the five v449 speaker columns; privacy policy GET/PUT/effective; hide-not-delete of a voice-made name; an audited voiceprint purge, including (on the REAL OpenSearch, through `lib/os-probe.py`) removal of an unstamped speaker document from every index while an out-of-scope decoy stays and a residual that names all ten measures at 0; a privacy-switch relabel that makes a voice-made name leave and re-enter the real chunk index through the actual resync worker, with the app's own drift scan seeing a stale index and clean after each relabel; a GPU pipeline check (a completed file with segments, diarized speakers and a diarization engine, and no torchcodec line in the worker log); txt/json/csv/srt/vtt/md/docx/pdf exports as real files; notification post-processing stages; organization routes 404 on community; the AWS-bucket failure message; the newest completed video's stored thumbnail is a non-empty image in the configured format (the rehearsal media includes a video, so a build whose FFmpeg lacks libwebp fails); every chunk of the newest completed file carries an embedding in the real chunk index (a stack whose neural search never came up fails; a configuration that disables it is an explicit SKIP). Upgrade only: the `privacy.identity_source_backfill` record, pre-existing speakers keeping their `display_name`, row counts of media_file/transcript_segment/speaker/task before and after (all populated before, none lost), the backfill's `stamped` equal to the table, and v448 resolving duplicate and superseded active task rows seeded before the upgrade, with the unique index present and a duplicate refused | **Does not prove**: the voice-made name is *seeded by SQL* (a real voiceprint match is not driven), so the hide/restore and purge checks prove the read policy and the purge, not the matcher; the audit-store readback is SKIPPED where `AUDIT_LOG_TO_OPENSEARCH` is off (the purge status's own audit reference is still asserted); the Gender "skipped when attributes pre-exist" branch is SKIPPED when detection itself wrote the attributes; the `skipped`/`done` outcome of the other stages is not checked beyond "terminal and not failed"; the pre-upgrade speaker names are compared only when the FROM schema has `display_name` and the corpus has speakers; the purge is irreversible and runs before the rollback tail (the rollback restores the pre-upgrade backup over it); lite skips the mutating, GPU and populated-upgrade checks; only the instance voiceprint switch is flipped (user and organization switches are covered by unit/API tests, not here); the purge is checked on documents the check seeds itself; reranker behaviour on the real engine is `tests/integration/test_reranker_engine_live.py`, not here; the GPU check asserts a pipeline ran, not transcript quality; the v448 index build is exercised on a few rows, so its lock time on a large `task` table is unmeasured; the GPU leg is the fresh-install and upgrade scenarios themselves (`TEST_USE_GPU`, default GPU 1), and `--cpu` records an explicit SKIP, never a silent one. Self-test: `selftest-feature-checks.sh` (an in-memory backend model with one defect injected at a time; no stack needed) |
| Dev gate — privacy planes on real services | `run-integration-tests.sh`, `-m integration` phase: `backend/tests/integration/test_privacy_real_opensearch.py` | Real OpenSearch on throwaway uuid-named indices (real chunk mapping; v3, v4, alias and legacy backup): drift detection and the resync selection, purge deleting by Postgres id from every index including UNSTAMPED documents, organization purge reaching stamped orphans but not another organization, residual counting an alias and its index once, an unreachable store reading as unmeasured. | **Does not prove**: the real `search_index_maintenance` or re-index pipeline writes the label (the re-index dispatch is a recorder here; the rehearsal's `fc_check_label_index_resync` covers the live path); org/user switch layers on a real index; `benchmark_rag` itself (it needs a seeded corpus, a settled index and an LLM); the integration phase skips these when no OpenSearch answers, so a stack-down run proves nothing |
| Prod — PKI/mTLS | Stage 3 | Real: client-cert auth, cert-less request rejected at the TLS layer | Prod+nginx only by design — no dev-mode variant exists (Vite can't terminate mTLS) |
| Prod — lite/gpu-scale as deployment modes | — | Compose-validated only (Stage 1.6) | No separate prod runtime pass — deliberate scope decision, since prod images behave identically to dev images for these flags and Stage 2 already proves the runtime behavior |
| Offline / air-gapped | Stage 1.6 (configuration) and rehearsal Scenario O (`test-offline-install.sh`, criterion `offline-install`) | Real: the offline package is built from a provisioned model cache, its installer runs as root in a helper container with `--network none`, the stack starts on an `internal: true` network, the daemon records no image pull during the run, every loaded image id equals the package's, and one short file uploads, reaches COMPLETED and is found by search | **Does not prove**: a GPU install (CPU by default; `OT_OFFLINE_USE_GPU=true` adds the card), arm64 packages, the Windows installer, or a host with a real air gap (the isolation is a container network, not a cable); one short clip is transcribed, not a library |
| Image/release gates | Stage 4 | Real: scan/build/publish/promote wiring | `scan`'s security-tooling check is warn-severity, not blocking — verify trivy/grype/syft are on `PATH` before relying on it |

**Pattern to watch for**: nearly every gap this repo has found (#598–#604) was a script or
feature that looked covered because *something* referenced it — a doc section, a `RUN_*` env var,
a constant — but nothing exercised the actual failure path. When adding a new script or rehearsal
leg, ask "what does this look like when it silently does nothing, or does the wrong thing and
still exits 0?" and write that test first.


## Build once: test wave, soak and release checks on one set of images

Images are built once and every check runs against those images. The tools that make that
checkable:

| Tool | What it does |
|---|---|
| `./scripts/release/release.sh build vX.Y.Z` | Builds every leg once. `BUILD_TIME`/`SOURCE_DATE_EPOCH` come from the commit, and a re-run at the same clean HEAD reuses the legs (`legs.meta`); `RELEASE_BUILD_FORCE=1` rebuilds |
| `./opentr.sh start dev\|prod ... --local-images vX.Y.Z` | Runs those legs; builds nothing (dev builds only its dev-only frontend/docs images, unless `--no-build`) |
| `./opentr.sh start ... --no-build` | `up --no-build --pull never`: the images already in the daemon, never a build |
| `./opentr.sh fresh-destroy <name> --yes --keep-images` | New database, same images |
| `python3 scripts/test/stack-images.py record\|assert --fresh <name>` | Writes, then later asserts, the image ID of every service |
| `OT_GATE_START_FLAGS="--local-images vX.Y.Z"` | Makes every stack start `run-dev-tests.sh` makes keep those images |

The order, with `N` a free port offset:

```bash
# 1. Build once (pushes nothing).
./scripts/release/release.sh build vX.Y.Z
# 2. The pre-soak test wave on those images, then record their IDs.
./opentr.sh start dev --fresh gs --port-offset N --gpu-device 1 --local-images vX.Y.Z
python3 scripts/test/stack-images.py record --fresh gs --out .release/vX.Y.Z/wave-images.tsv
scripts/dev/safe-precommit.sh run --all-files
scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push
OT_GATE_START_FLAGS="--local-images vX.Y.Z" ./scripts/test/run-dev-tests.sh --full --fresh gs
./opentr.sh stop --fresh gs                # never fresh-destroy without --keep-images here
# 3. The multi-GPU soak on the SAME images, asserted.
./opentr.sh start dev --fresh gs --gpu-scale --local-images vX.Y.Z --no-build
python3 scripts/test/stack-images.py assert --fresh gs --in .release/vX.Y.Z/wave-images.tsv
# 4. Final release checks: build is reused, test and scan run on the legs.
./scripts/release/release.sh run vX.Y.Z --only build,test,scan
OT_LOCAL_IMAGES_TAG=vX.Y.Z scripts/test/test-matrix.sh pre-release --yes
# 5. Rehearse the unpushed commit (the live stack stopped).
RELEASE_REHEARSE_SOURCE=local ./scripts/release/release.sh rehearse vX.Y.Z --yes
```


## CI/CD readiness

- Every leg is non-interactive (`--yes` bypasses confirmation prompts).
- Exit codes follow `release.sh`'s stable contract: `0` pass, `1` gate failed, `2` misuse, `3`
  precondition unmet, `4` operator abort, `5` NOT MEASURED (every leg that ran passed, but at
  least one reported it could not measure).
- `--json` output matches `release.sh`'s shape: `{stage, leg, status, criteria[], next[]}`.
- State is held in a gitignored per-run ledger; nothing persists across invocations except that.
- Stage 1 needs no GPU and is the CI-safe subset. Stages 2-4 need a GPU runner and a stack that
  only one job touches at a time — serialize, never fan out in parallel.
- **No AWS-specific logic, credentials, registry names, or pipeline definitions belong in this
  repo.** The core is vendor-clean (see `backend/CLAUDE.md`'s note on the absence of
  `app/services/cloud`). A future consumer, such as a separate deployment repo or a CI job,
  shells out to `scripts/test/test-matrix.sh <stage> --json --yes` and reads the exit code. That's
  the entire contract surface this repo owns, in the same spirit
  `scripts/release/release-criteria.yaml` states for its own gates: "If a second consumer ever
  appears (a CI job, an AWS promotion job), add its stage here and wire it the same way —
  bidirectionally, or not at all."
