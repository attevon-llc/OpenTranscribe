# Facts repeated across languages (XL-2, R2)

- Audited tree: `315804c91` (hardening/phase-1, worktree `.claude/worktrees/xl-2`), read-only.
- Plan: [12, XL-2](../12-cross-language-drift-audit.md#xl-2-facts-repeated-across-languages-r2).
  Verified by XL-3. Checks are added by XL-4, one per row of the table below.
- Inputs used instead of re-deriving: ENV-0 (`env-classification.tsv`, setting defaults), JOB-1
  (`jobs.tsv`, task to queue), CTR-1 (`containers.md` section 8, pinned third-party images and
  the scripts that run an image by name), ROOT-1 (`root-and-scripts.md`, compose files and
  paths), FE-1 (`frontend.md` section 3, business rules the SPA repeats), BE-1 (`backend.md` on
  `hardening/phase-1`, read with `git show`).
- Method: compose files parsed with PyYAML (services, `ports:`, `image:`, `container_name:`,
  `command:`, healthchecks); every other copy found with `rg -n -w` over `git ls-files` (hidden
  files included, `docs/design/repo-hardening/` and `CHANGELOG.md` excluded); each copy compared
  by a scratch script, not by eye. Commands are given per finding. Nothing was run against a
  stack.

## 1. One row per fact

"Check" is what keeps the copies equal today. "XL-4" is the check that closes the row. The
last column names the work item that changes the copies (per the owned-files table of plan 15).

| # | Fact | Source of truth | Where else it is written | Check today | Generate or check | XL-4 | Copies changed by | verified |
|---|---|---|---|---|---|---|---|---|
| 1 | API shapes | Pydantic schemas, via `backend/openapi.json` | `frontend/src/lib/api/generated/openapi.d.ts`; hand types in `frontend/src/lib/types/*.ts` | `openapi-snapshot`, `api-types-current` | Generated | Covered; rows 16 to 18 move hand mirrors onto it | BE-7, FE-9 | confirmed (hooks openapi-snapshot and api-types-current exist; backend/openapi.json and openapi.d.ts present) |
| 2 | Live socket protocol | Rust serde types, `engine/proto/ot_engine/live/v1/live.schema.json` | `frontend/src/lib/live/generated/protocol.d.ts` | `live-types-current` | Generated | Covered | none | confirmed (live.schema.json, protocol.d.ts and hook live-types-current exist) |
| 3 | Engine contract | `engine/proto/ot_engine/v1/engine.proto` | `backend/app/engine_client/_gen/` | `engine-proto-drift`, `buf-breaking` | Generated | Covered | none | confirmed (engine.proto, backend/app/engine\_client/\_gen, hooks engine-proto-drift and buf-breaking exist) |
| 4 | Model catalog | Engine manifest (`engine/config/models.gen.json`) | Backend catalog | `engine-model-catalog-drift` | Generated | Covered | none | confirmed (engine/config/models.gen.json and hook engine-model-catalog-drift exist) |
| 5 | Version | `VERSION` | Package manifests, images | `version-consistency` | Checked | Covered | K8S-2 (adds the chart) | confirmed (VERSION and hook version-consistency exist) |
| 6 | Setting defaults | Settings classes (`backend/app/core/settings_*.py`) | Compose `${VAR:-default}`, `.env.example`, docs | Nothing (3 conflicts, ENV-0) | Generated reference page plus a default-equality test | ENV-3's test | ENV-3 | confirmed (backend/app/core/settings\_\*.py exist; ENV-0 header records default conflicts F1 and F4; the count 3 was not re-derived) |
| 7 | Published host ports | `ports:` of the compose files | `opentr.sh` `FRESH_*_PORT_VARS`; `scripts/lib/stack_core.py` `PORT_TABLE`, `STOCK_BASE`; `scripts/lib/fresh-prod.sh`, `bench-rag.sh`; `.env.example`; managers, installers, `windows-installer/`; docs; tests. 28 ports, about 1,475 `rg -w` hits outside `engine/` and `tools/` | Partly: `test_stack_target.py` (opentr.sh arrays vs `PORT_TABLE`), `test_opentr_fresh_aux_isolation.py` (prod, nginx and pki overlays vs `fresh-prod.sh`) | Checked | `test_port_defaults_agree.py` (compose, opentr.sh arrays, `STOCK_BASE`, `.env.example`); a `port` kind in `check_docs_vs_code.py` (a `localhost:N` beside a service name matches that service) | CMP-1 (F6), DOC-1b (F4), SH-1 and ENV-3 (F3) | corrected: 31 port variables in the compose files (30 distinct defaults, PKI\_HTTPS\_PORT has 2), PORT\_TABLE has 26 rows; 28 ports and 1,475 hits were not reproduced; the named arrays and tests exist |
| 8 | Container ports | `engine/config/defaults.toml` (8710, 8711); `backend/app/internal_rpc/server.py` `PORT` (8720); backend 8080 (`Dockerfile.prod` `EXPOSE`) | `docker-compose.yml` (`OT_ENGINE_URL` ten times, healthchecks), `docker-compose.engine-scale.yml`, `backend/app/engine_client/location.py` `DEFAULT_URL`, `admin_status.py` `DEFAULT_GRPC_PORT`, `engine/docker/Dockerfile` `EXPOSE`, three nginx configs, `frontend/vite.config.ts`, `monitoring/prometheus/prometheus.yml` | Nothing across files | Checked | `test_container_ports_agree.py`: each internal port equal in its source, `EXPOSE`, compose, nginx, Vite and the backend defaults | CMP-1 (compose anchor for `OT_ENGINE_URL`), DOC-2 (F14) | confirmed (8710/8711 in defaults.toml, 8720 PORT, EXPOSE 8080 and 8710 8711; OT\_ENGINE\_URL set 10 times in docker-compose.yml, an 11th line is a comment) |
| 9 | Compose service names | Compose `services:` (47) | 14 hand lists of the backend-image services and 3 of the GPU-holding subset (F12); `scripts/lib/restart-services.sh`; nginx upstreams; Prometheus targets; docs and skills | Per list only (`test_stop_grace_period_wiring.py`, `test_opentr_stop_container_scoping.py`); names in commands: clean (section 3) | Checked against compose | `test_service_sets_match_compose.py`: each list equals the compose set it names, or a written subset | CLI-1 (`opentr.sh`), SH-1 (`scripts/`), DOC-1a (docs-site), DOC-2 (`docs/`) | confirmed (47 distinct compose services; both named tests and scripts/lib/restart-services.sh exist; list counts 14 and 3 not re-derived exactly) |
| 10 | Container names, project name | `container_name:` (`opentranscribe-*`, 18 in the base file); project `opentranscribe` | `docker exec opentranscribe-*` and similar in 35 files (13 names); 49 `COMPOSE_PROJECT_NAME:-opentranscribe`-style defaults in 27 files; `opentr.sh` `FRESH_NAMED_SERVICES` | `test_opentr_fresh_aux_isolation.py` (container names re-pinned under `--fresh`) | Checked | Every `docker exec opentranscribe-<x>` names a `container_name` (all 13 do today) | none today | corrected: 13 names and 18 container\_name hold; docker exec/logs sites are in 36 files (35 stated); 49 defaults in 27 files not reproduced: 'COMPOSE\_PROJECT\_NAME:-opentranscribe' = 16 in 8 files |
| 11 | Engine fleet host names | `docker-compose.engine-scale.yml` (`ot-engine-b`, `-c`, `-d`) | `scripts/lib/engine-scale.sh` `ENGINE_SCALE_SLOTS`; `frontend/vite.config.ts` `LIVE_ENGINE_HOSTS`; `$live_upstream` maps in `frontend/nginx.conf`, `frontend/nginx-pki.conf`, `nginx/site.conf.template` | `test_nginx_live_route.py` (nginx and Vite vs the overlay) | Checked | Add `ENGINE_SCALE_SLOTS` to the same test | none today | confirmed (ENGINE\_SCALE\_SLOTS=(b c d), LIVE\_ENGINE\_HOSTS, live\_upstream in 3 nginx files, test\_nginx\_live\_route.py) |
| 12 | Image repositories | `scripts/lib/component-platforms.sh` (the component list; it has no repository column) | `docker-build-push.sh` `REPO_*`; `scripts/release/40-build.sh` `REPO_FOR_COMPONENT`; `scripts/security-scan.sh` `SCAN_COMPONENT_REPO`; `scripts/lib/image-source.sh`, `prod-images.sh`; both offline builders; `download-models.sh`; compose prod, lite, offline, override, bench; `engine/crates/ot-engine-server/src/image_tiers.rs` `image_for` | Partly: `test-scan-not-a-pass.sh` (component list), `test_pipeline_docs_tables.py` (generated docs table) | Generated: one `COMPONENT_REPO` map, read by the shell; checked for Rust and compose | `test_image_repositories_agree.py` (F11) | CTR-4 (build script and its libraries), CTR-3 (`image:` lines), RS-4 (`image_tiers.rs`) | confirmed (REPO\_\* x5 in docker-build-push.sh, REPO\_FOR\_COMPONENT 8 in 40-build.sh, SCAN\_COMPONENT\_REPO 10, image\_for 6 engine repos; named tests exist) |
| 13 | Queue names | `backend/app/core/queues.py` `CeleryQueues` (11) and `celery_routing.py` | `-Q` lists of 8 workers in `docker-compose.yml` and `docker-compose.gpu-scale.yml`; healthcheck host names; Prometheus rule tests (`gpu`, `cpu`) | `test_lite_mode_queue_consumers.py` (lite); healthcheck host names: clean (section 3) | Checked; queue map page generated | JOB-3's guard (each queue has one consumer per compose layout), plus F2's case | JOB-3, FP-2 | confirmed (CeleryQueues has 11; 7 -Q lists in docker-compose.yml plus 1 in gpu-scale = 8; test\_lite\_mode\_queue\_consumers.py exists) |
| 14 | Queue names in the UI | Same as 13 (the stats API returns all 11 plus `total`) | `frontend/src/lib/i18n/keyMaps.ts` `QUEUE_NAME_KEYS`; `SystemStatisticsPanel.svelte`; `ProcessingDetailsModal.svelte` `queueDescriptions` (5 of 11 each) | Nothing | Checked | `QUEUE_NAME_KEYS` keys equal `CeleryQueues.ALL` (vitest reading `queues.py`, as `media.status.test.ts` does) | FE-3 then FE-9 (F1) | confirmed (QUEUE\_NAME\_KEYS, panel list and queueDescriptions each hold 5 of 11) |
| 15 | Metrics scrape targets | Compose services that expose metrics | `monitoring/prometheus/prometheus.yml` | `test_monitoring_alerting_wiring.py` (rules wiring, not targets) | Checked | Every target is a compose service; every service with a metrics endpoint is scraped or listed with a reason (F13) | FP-2 (worker targets), OBS-4 | confirmed (prometheus.yml has no ot-engine job; test\_monitoring\_alerting\_wiring.py exists) |
| 16 | File status words | `backend/app/core/enums.py` `FileStatus` (10) | `openapi.d.ts` (generated); `frontend/src/lib/types/media.ts` `MediaFileStatus` (hand); `lib/fileStatus/statusVariant.ts`; `statusLabel.ts` and two `formatStatus` copies (FE-1 4a); locale keys | `media.status.test.ts` (reads `enums.py`) | Generated | Delete the hand union, use `components['schemas']['FileStatus']` (F9) | FE-9 | confirmed (FileStatus has 10 members; media.status.test.ts reads enums.py; statusVariant.ts, statusLabel.ts, formatStatus in 2 components) |
| 17 | Task status words | `backend/app/utils/task_utils.py` `TASK_STATUS_*` (6) | 64 literal sites in 25 files of `backend/app`; `models/media.py` `Task.status` comment (lists 4); frontend `TaskDetail.status: string` | Nothing | Generated after a `TaskStatus` enum reaches the wire | `TaskStatus` StrEnum used by the model and schemas (F8) | BE-3, then BE-7 (schema and `openapi.json`), FE-9 | corrected: 64 literal lines holds but in 29 files (not 25) by the F8 pattern over backend/app; TASK\_STATUS\_\* has 6; Task.status comment lists 4 |
| 18 | Error reason words | `backend/app/services/error_categorization_service.py` `UserErrorReason` (13) | `frontend/src/lib/types/media.ts` `MediaErrorReason` (hand); `lib/i18n/mediaErrors.ts` | Nothing (equal today, 13 and 13) | Generated | `error_reason` typed as the enum in the schema (F9) | BE-7, FE-9 | confirmed (UserErrorReason 13 members, MediaErrorReason 13) |
| 19 | Socket notification types | `backend/app/core/constants.py` `NOTIFICATION_TYPE_*` (28), plus literals at send sites | `frontend/src/lib/notifications/types.ts` `NOTIFICATION_TYPES` (49); `lib/websocket/frameRouting.ts` `FRAME_ROUTES`; `retention.ts`, `titles.ts`, `jobGrouping.ts`, `display.ts` | Frontend-internal only (`frameRouting.test.ts`, the retention test) | Checked (or exported to the contract) | A `NotificationType` StrEnum; a test that the backend's set is inside `NOTIFICATION_TYPES` plus `FRAME_ROUTES` keys (F7) | BE-3, BE-7, FE-9 | confirmed (28 NOTIFICATION\_TYPE\_\* constants, 49 frontend NOTIFICATION\_TYPES; named frontend files exist) |
| 20 | Progress stage words | `engine.proto` `ProgressStage` (5) mapped to `enums.py` `TranscriptionStage` (5) by `engine_client/mapping.py` | `frontend/src/lib/notifications/processingJob.ts` `TRANSCRIPTION_STAGES`; `engine_client/progress.py` bands | `test_transcription_stage_wire.py` (backend vs frontend), `test_engine_contract_mapping.py` | Checked | Covered; F10 fixes the docstring | BE-8a | confirmed (ProgressStage 5 mapped to TranscriptionStage 5 in mapping.py; both tests exist) |
| 21 | Shipped files, online install | `release-manifest.txt` (43 rows) | `setup-opentranscribe.sh`, `opentranscribe.sh update-full`, `release-validate.yml` read it | `test_release_manifest.py`, `test_install_closure.py` (closure 1), `test_compose_chain_manifest_optional.py` | Single list | Covered | UPG-1, ROOT-2, SH-1, FP-2, FP-4 | confirmed (43 data rows in release-manifest.txt; release-validate.yml reads it; the three tests exist) |
| 22 | Shipped files, offline package | `scripts/build-offline-package.sh` (its `cp` lines and `APPLICATION_IMAGES`) | `install-offline-package.sh`, `opentr-offline.sh` | `test_install_closure.py` (closure 2) | Checked | Covered | SH-1 | confirmed (APPLICATION\_IMAGES and cp lines in build-offline-package.sh; test\_install\_closure.py exists) |
| 23 | Shipped files, Windows package | `scripts/build-windows-installer.sh` (a hand twin of 22) | `windows-installer/installer.iss` `[Files]`, `run_opentranscribe.bat` | Nothing | One shared list in `scripts/offline-common.sh` (already sourced by both builders) | Extend `test_install_closure.py` to the Windows builder and `.bat` (F5) | SH-1 | confirmed (build-windows-installer.sh has its own APPLICATION\_IMAGES; installer.iss [Files] and run\_opentranscribe.bat exist; no Windows closure test) |

## 2. Findings

Classes as in the `codebase-audit` skill: LIVE (reachable today, configuration named), LATENT
(real drift, no failure path yet), NOT A DEFECT. Each is fixed by the work item named; none is
fixed here (read-only lane).

### F1. LIVE: the admin queue panel hides the transcription queue

- **Where:** `frontend/src/components/settings/SystemStatisticsPanel.svelte` (queue bars),
  `ProcessingDetailsModal.svelte` (`queueDescriptions` and its `#each`),
  `frontend/src/lib/i18n/keyMaps.ts` `QUEUE_NAME_KEYS`, locale key
  `settings.statistics.queueDescGpu` = "Transcription & diarization".
- **Evidence:** both components list `gpu, download, nlp, embedding, cpu`. `GET` system stats
  returns every queue of `CeleryQueues.ALL` plus `total` (`backend/app/utils/stats_helpers.py`
  `get_queue_depths`, `backend/app/core/celery_metrics.py`). Transcription runs on `engine`:
  `celery_routing.py` routes `transcription.engine_job` and `rediarize` to `CeleryQueues.ENGINE`,
  and `tasks/transcription/dispatch.py` publishes `engine_job` with `queue=CeleryQueues.ENGINE`.
  `gpu` holds only `GPU_PREFERRED_TASKS` (two speaker tasks; `jobs.tsv` agrees).
- **Effect (default configuration):** with files waiting, the panel shows a total and no line
  for it; the one line it labels "Transcription & diarization" is a queue transcription never
  uses. `utility`, `cloud-asr`, `redaction`, `voiceprint-upgrade` and `celery` are also hidden.
- **Fix:** render the queues the API returns (keys of `stats.queues` without `total`), with a
  label and a description for each of the 11, in all 12 locales; correct the `gpu` description.
  Test: a vitest that `QUEUE_NAME_KEYS` keys equal `CeleryQueues.ALL` read from `queues.py`
  (fails today: 5 against 11), and a component test that an `engine` depth renders.
- **Screens to look at:** Settings, System statistics card (light and dark; `en` and `ar` for
  right to left), and the Processing details modal opened from it.
- **Lane:** FE-3 (settings screens), then FE-9; locale keys with them.

### F2. LIVE under `--gpu-scale`: the scaled worker is sized for jobs it never takes

- **Where:** `docker-compose.gpu-scale.yml` `celery-worker-gpu-scaled` (`-Q gpu`,
  `--concurrency=${GPU_SCALE_WORKERS:-${OT_ENGINE_MAX_INFLIGHT:-2}}`);
  `scripts/lib/engine-scale.sh` (header and `GPU_SCALE_WORKERS = engines x OT_ENGINE_MAX_INFLIGHT`,
  then prints "queue workers feeding them: N"); root `CLAUDE.md` ("docker-compose.gpu-scale.yml
  is now only the queue worker that feeds them"); `backend/app/tasks/CLAUDE.md` (Multi-GPU bullet).
- **Evidence:** engine jobs are on the `engine` queue (F1), which only
  `celery-cloud-asr-worker` consumes (`-Q cloud-asr,engine`,
  `--concurrency=${CLOUD_ASR_CONCURRENCY:-16}`). No overlay adds `engine` to the scaled worker
  (`rg -n 'celery-worker-gpu-scaled' -A 6` over the engine-scale, override and prod overlays: no
  `command`). So the engines are fed at `CLOUD_ASR_CONCURRENCY`, whatever the card count, and
  `GPU_SCALE_WORKERS` sizes a worker for the two-task `gpu` queue.
- **Effect:** a fleet of more than 16 in-flight slots (for example 4 cards at
  `OT_ENGINE_MAX_INFLIGHT=8`) is capped at 16 with no message; the start banner states a number
  that is not the feed. Proven in source only, not measured on a stack.
- **Fix:** decide the queue that feeds the engines in one place (JOB-3's queue map), size its
  consumer from the engine count, and drop or shrink the scaled worker to what `gpu` needs
  (FP-2 merges workers). Correct both `CLAUDE.md` texts in the same change. Test: the per-layout
  consumer test of JOB-3 with the `--gpu-scale` chain, asserting the `engine` consumer's
  concurrency follows `ENGINE_GPU_DEVICE_IDS`.
- **Lane:** JOB-3 (queue map, consumer test), FP-2 (worker merge), DOC-1b (root `CLAUDE.md`),
  DOC-3b (`backend/app/tasks/CLAUDE.md`).

### F3. LIVE: three scripts print an API documentation address that does not exist

- **Where:** `opentranscribe.sh:1363`, `setup-opentranscribe.sh:2419`,
  `scripts/opentr-info.sh:69`: `http://localhost:${BACKEND_PORT:-5174}/docs`.
- **Evidence:** `backend/app/main.py` `_resolve_docs_urls` mounts Swagger at
  `f"{settings.API_PREFIX}/docs"`, and `API_PREFIX = "/api"` (`core/config.py`); no route serves
  `/docs`. In a hardened deployment (`ENVIRONMENT` unset or not a relaxed value, which is what an install
  the managers write gets) the docs are off unless `ENABLE_API_DOCS=true`. `windows-installer`
  `README-WINDOWS.md`, `after-install.txt` and `run_opentranscribe.bat` print `/api/docs`
  (right path).
- **Fix:** print `/api/docs` and only when the docs are on (dev, or `ENABLE_API_DOCS=true`). Test:
  a unit test over the three banners (fails today on `/docs`).
- **Lane:** SH-1 (`scripts/opentr-info.sh`); ENV-3, the phase-3b owner of both managers, for the
  other two lines.

### F4. LIVE (docs): "OpenSearch Dashboards" on port 5181

- **Where:** `windows-installer/run_opentranscribe.bat:266`, `after-install.txt:44`,
  `INSTALL-WINDOWS.md:528`.
- **Evidence:** no compose file defines an OpenSearch Dashboards service
  (`rg -n -i 'opensearch-dashboards'` finds only these three lines). Host 5181 is
  `OPENSEARCH_ADMIN_PORT`, published to container port 9600 (the performance analyzer) in
  `docker-compose.yml`, and the Windows package runs that base file.
- **Fix:** delete the three lines (or name the admin port for what it is). The XL-4 `port` kind
  in `check_docs_vs_code.py` catches the next one.
- **Lane:** DOC-1b (`INSTALL-WINDOWS.md` is on its list); the coordinator gives it the `.bat` and
  `.txt` lines too (no plan row owns the content of those two files; ROOT-2 owns only their
  paths).

### F5. LIVE when `OT_IMAGE_TAG` is set: the Windows package asks for images it did not save

- **Where:** `scripts/build-windows-installer.sh` (`APPLICATION_IMAGES` and `copy_configuration`).
- **Evidence:** the builder pulls and saves `davidamacey/opentranscribe-*:${OT_IMAGE_TAG:-latest}`
  but copies `docker-compose.offline.yml` unchanged (`:latest`, `pull_policy: never`). The
  Linux twin rewrites the packaged file (`build-offline-package.sh`, loop over the four
  repositories). The Windows file says so itself, in a comment headed "Unlike the Linux packager"
  that ends "Left as a known gap". A known problem kept only in a comment is not allowed
  (README, "Findings are fixed").
- **Fix:** move the tag-sync loop and the `APPLICATION_IMAGES` list into
  `scripts/offline-common.sh`, which both builders already source, and call it from both. Test:
  extend `test_install_closure.py` (or a new tooling test) to run the sync on a temp copy with
  `OT_IMAGE_TAG=v9.9.9` for both builders.
- **Lane:** SH-1.

### F6. LATENT: two defaults for `PKI_HTTPS_PORT`

- **Where:** `docker-compose.pki-dev.yml:45` (and its header comment, line 21):
  `${PKI_HTTPS_PORT:-8443}`. Every other copy says 5182: `docker-compose.pki.yml:54`,
  `opentr.sh` (`FRESH_PKI_PORT_VARS`, `add_pki_overlay`), `scripts/lib/fresh-prod.sh`,
  `scripts/pki/generate-test-env.sh`, `run-pki-e2e-leg.sh`, `test-pki-auth.sh`,
  `.env.test.example`.
- **Evidence:** the comparison of every `${X_PORT:-N}` in the compose files with the
  `opentr.sh`/`scripts/lib` arrays and `.env.example` finds this one difference among 31
  variables. Through `./opentr.sh start dev --with-pki` it is masked: the sourced
  `pki-test.env` exports 5182 before compose runs.
- **Reachable by:** a bare `docker compose ... -f docker-compose.pki-dev.yml` (which the root
  `CLAUDE.md` forbids, but the file's own header shows) publishes 8443 while the tests and
  messages use 5182.
- **Fix:** default 5182 in both lines of `docker-compose.pki-dev.yml`. Test: XL-4's
  `test_port_defaults_agree.py` (fails today on this variable).
- **Lane:** CMP-1.

### F7. LATENT: socket notification types have two vocabularies and no parity test

- **Evidence:** 28 `NOTIFICATION_TYPE_*` constants in `core/constants.py`. Five are unused
  because senders spell the value instead (`REINDEX_STOPPED`, `MIGRATION_PROGRESS`,
  `FILE_CREATED`, `TRANSCRIPTION_STATUS`, `SUMMARIZATION_STATUS`); across all 28 values, 22
  literal spellings in 18 files of `backend/app`. `NOTIFICATION_TYPE_SPEAKER_MATCH` is dead: no
  sender uses `"speaker_match"` as a type (the other hits are the table of that name). The
  frontend `NOTIFICATION_TYPES` (49) is typed by hand; `file_trashed` and `file_restored` reach
  the SPA through `FRAME_ROUTES` instead; `speakers_bulk_updated` is documented as deliberately
  unhandled (`api/endpoints/speaker_match_notify.py`).
- **Fix:** a `NotificationType` StrEnum in `core/enums.py` replacing the constants and every
  literal; delete `SPEAKER_MATCH`; a backend test that lists every type sent (the enum is the
  list) and a frontend vitest that reads it and finds each in `NOTIFICATION_TYPES` or
  `FRAME_ROUTES`, with the deliberate exceptions written in the test.
- **Lane:** BE-3 (core constants split), BE-7 (dead constant), FE-9 (frontend test).

### F8. LATENT: task status words spelled 64 times

- **Evidence:** `TASK_STATUS_PENDING`, `_IN_PROGRESS`, `_COMPLETED`, `_FAILED`, `_SKIPPED`,
  `_WAITING` exist in `utils/task_utils.py`, yet
  `rg -n "Task\.status\s*(==|!=|\.in_)|task\.status\s*(==|=|!=)\s*[\"']|status=[\"'](pending|in_progress|completed|failed)[\"']" backend/app`
  filtered to those words gives 64 lines in 25 files. The column comment in `models/media.py`
  (`Task.status`) lists four of the six values. The wire type is `str`, so the SPA has no list
  at all (`frontend/src/lib/types/fileStatus.ts` `TaskDetail.status: string`).
- **Fix:** a `TaskStatus` StrEnum in `core/enums.py`, used by the model, the helpers and the
  response schemas (then `openapi.json` and the generated types carry it); replace the literals.
- **Lane:** BE-3 (the enum), BE-7 (schemas and `openapi.json`), FE-9 (consume the generated
  type).

### F9. LATENT, with a false comment: hand mirrors of generated enums

- **Evidence:** `frontend/src/lib/types/media.ts` `MediaFileStatus` and its pin test
  `media.status.test.ts` both say "there is no codegen and no `openapi-typescript`".
  `frontend/package.json` has `openapi-typescript` 7.13.0 and `generate:api-types`, and
  `openapi.d.ts` already has `FileStatus` with the same 10 values. `MediaErrorReason` (same file)
  mirrors `UserErrorReason` by hand, with no test; equal today (13 and 13), but `error_reason`
  is a plain string on the wire, so nothing would notice a new reason.
- **Fix:** `MediaFileStatus = components['schemas']['FileStatus']`; type `error_reason` as
  `UserErrorReason` in the schema and derive `MediaErrorReason` the same way; delete the pin test
  with a parity-ledger row (TST-7), since `api-types-current` now does its job.
- **Lane:** BE-7 (schema), FE-9 (types, the ledger row).

### F10. LATENT: a docstring says the engine needs no stage translation

- **Where:** `backend/app/core/enums.py` `TranscriptionStage` docstring: "The engine emits these
  directly, so there is no second, engine-internal stage vocabulary to translate."
- **Evidence:** `engine.proto` `ProgressStage` has `FETCH, DECODE, TRANSCRIBE, DIARIZE, ASSEMBLE`,
  and `engine_client/mapping.py` maps them onto `PREPARE, TRANSCRIBE, DIARIZE, FINALIZE` (and
  `progress.py` gives each a band).
- **Fix:** say that the engine's stages are mapped in `engine_client/mapping.py`.
- **Lane:** BE-8a (docstrings of `core`).

### F11. LATENT: the component-to-repository map is written five times

- **Evidence:** `docker-build-push.sh` (`REPO_BACKEND` and four more, engine legs as
  `${REPO_ENGINE}-<suffix>`), `scripts/release/40-build.sh` `REPO_FOR_COMPONENT` (8, no frontend
  or docs), `scripts/security-scan.sh` `SCAN_COMPONENT_REPO` (10), `scripts/lib/image-source.sh`
  (suffix names), `image_tiers.rs` `image_for` (the 6 engine repositories as Rust literals).
  They agree today. The component id `lite` maps to `opentranscribe-backend-lite` while
  `engine-lite` maps to `opentranscribe-engine-lite`, so no rule derives one from the other.
- **Fix:** add a `COMPONENT_REPO` map to `scripts/lib/component-platforms.sh` (already the
  declared single home for components and platforms); the shell readers use it; a tooling test
  checks `image_tiers.rs`, the compose `image:` defaults and both offline builders against it.
- **Lane:** CTR-4 (build script and libraries), CTR-3 (`image:` lines), RS-4 (Rust side).

### F12. LATENT: hand lists of the backend services

- **Evidence:** 14 full lists of the services built from the backend image, 3 of the GPU-holding
  subset (`scripts/common.sh` `ot_drain_gpu_workers`, `opentranscribe.sh:68`, the `case` in
  `opentr.sh` stop). Full lists: `opentr.sh` `FRESH_NAMED_SERVICES`, `FRESH_BAKED_SERVICES`, the
  rebuild call; `scripts/common.sh` (two); `scripts/lib/restart-services.sh`;
  `scripts/opentr-offline.sh` (two); `scripts/release-tests/test-upgrade.sh`;
  `docs-site/docs/operations/runbooks.md`, `backup-restore.md` (two);
  `docs/DEV_BACKEND_REDEPLOY.md` (two). The last one omits `celery-redaction`,
  `celery-cloud-asr-worker` and `internal-rpc`, so following it leaves three services on the old
  image.
- **Fix:** one function that derives the set from `docker compose config` (services whose image
  is the backend's), used by the scripts; docs point at `./opentr.sh rebuild-backend` instead of
  a list. Test: XL-4's `test_service_sets_match_compose.py`.
- **Lane:** CLI-1 (`opentr.sh`), SH-1 (`scripts/`), DOC-1a (docs-site), DOC-2 (`docs/`).

### F13. LATENT: the engines are not scraped

- **Evidence:** the engine serves `/metrics` (`engine/crates/ot-engine-server/tests/auth.rs`
  asserts 200 without a token); `monitoring/prometheus/prometheus.yml` has no `ot-engine` target,
  nor `ot-engine-b` to `-d`.
- **Fix:** add the engine job (one target per fleet engine), or write why not; XL-4's target test
  keeps it.
- **Lane:** FP-2 (worker and engine targets, phase 4) with OBS-4.

### F14. LATENT (docs): a hand nginx example proxies to the dev port

- **Where:** `docs/PKI_SETUP.md`, "Step 4: Configure Nginx for mTLS": `proxy_pass http://frontend:5173;`.
- **Evidence:** the production frontend image listens on 8080 (`frontend/Dockerfile.prod`
  `EXPOSE 8080`, `frontend/nginx.conf` `listen 8080`); 5173 is the Vite dev server only.
- **Lane:** DOC-2.

## 3. Negative results (checked, clean)

- Port defaults: compose, `opentr.sh`/`scripts/lib` arrays and `.env.example` agree for 30 of 31
  port variables (F6 is the one).
- Service names in commands: every `./opentr.sh logs|shell|restart <svc>` and
  `docker compose logs|exec|restart|stop|up -d|ps <svc>` in tracked Markdown, shell, Python,
  text and batch files names a compose service (the only non-matches are a test variable and an
  external vLLM container).
- Container names: the 13 names after `docker exec|logs|inspect|... opentranscribe-` all exist
  as a `container_name`.
- Worker host names: each worker's `--hostname`/`-n` equals the name its healthcheck pings (8 of
  8).
- Queues: all 11 queues of `CeleryQueues.ALL` have a consumer in `docker-compose.yml`.
- Engine fleet host names: equal in the overlay, Vite and the three nginx maps (already tested).
- Image tiers: `image_tiers.rs` names the same 6 engine repositories as `ENGINE_COMPONENTS`.
- File status: the DB column is `VARCHAR` since `v073` (no database copy of the enum).

## 4. Not verified

- No stack, browser or GPU run: F1's screens and F2's throughput are proven in source only.
- The full set of socket types the backend sends (F7) was not traced through every call path;
  the counts above are constants and literal sites. The `NotificationType` enum makes the set
  explicit.
- Docs ports were sampled by pairing a service word with `localhost:N`; a page that states a
  port without naming the service was not checked (the XL-4 `port` kind covers it).

## 5. Pending the wave run

Nothing: read-only, no test written. The tests named under XL-4 and in each finding are written
by those work items, each seen failing first.
