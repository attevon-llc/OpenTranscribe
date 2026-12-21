# Scripts reference: which script to reach for, scale testing, destructive operations

Moved from `scripts/CLAUDE.md`; script names are full paths. Newer than a header? The script header wins.

## Purpose

Scripts are grouped by job under `scripts/<group>/` (`build`, `dev`, `test`, `ops`, `security`, `guards`,
`bench`, `release`, `release-tests`, `engine`, `lib`, `cli`). **`scripts/README.md` holds a generated index of every
script, taken from its header; the build, offline-package and remote-builder detail is on the docs site
(`developer-guide/releasing.md`, `installation/offline-installation.md`) and the model-download and permission steps
on the installation pages. Don't duplicate them here.** This file covers what the index does not: which script to reach
for, and the destructive-operation warnings. Ratchet guards (`scripts/guards/`, baselines vs allowlists): `scripts/notes/ratchet-guards.md`; `scripts/dev/lane-check.sh` runs every fast whole-tree guard in one command (run it before reporting a lane).

## Which script to reach for

- **Playback load test (L-1)** — `playback-load-test.py --sessions N --video X --transcribe-file Y`
  (header and `--help` say how): N HLS viewers at 1x pace with seeks while one transcription runs; fails
  when the transcription slows over 10 % or p95 segment wait passes 6 s. A wave run on GPU 1 under the
  host lock; the gate arithmetic is unit-tested (`backend/tests/unit/tooling/test_playback_load_test.py`).
- **AMI-dev ASR rows through an engine (M5)** — `engine-asr-runs.py run|score` (header and `--help` say how; backend venv): per-job `asr.model`, `allow_reroute` False, bounded busy retries, WER with the Whisper normaliser via `scripts/bench/score_asr_parity.py`, words-timed count, RTF and engine VRAM peak, one run directory per model. A wave run on GPU 1; the retry and scoring glue is unit-tested (`backend/tests/unit/tooling/test_engine_asr_runs.py`).
- **Reading a benchmark run** — `run_report.py --run LABEL=DIR [--run ...] --ref REF_DIR --out DIR` (backend venv): one `report.md`/`report.html`/`report.json` with WER, cpWER, DER (collars 0.25 and 0), JER beside RTFx, stage times and VRAM, per recording and per run, deltas between runs, method notes, `n/m` for anything not measured. It calls the scorer CLIs with the paper's options and reads the `ot-parity-score/v1` files the paper pipeline also reads; no metric of its own. Details: `docs/whitepaper/RUNBOOK.md` ("Reading a benchmark run"); tests: `backend/tests/unit/tooling/test_run_report.py`. **Model ladder** (every ASR model with diarization on AMI/ICSI: WER, DER, RTFx, peak VRAM, best model per 4/6/8/12/24+ GB card): `paper_benchmark.py ladder plan|run|report`, a GPU-1 wave run under the host lock; recipe, `--with-fast-diarization`, INT8 exports in `scripts/notes/model-ladder.md`.
- **Stack drivers (REALAPP, T15)** — `stack-app-runs.py upload|idle|healthz|t15|batch-timing|soak-monitor|soak-report` (soak via a watch source: `scripts/notes/soak-watch-source.md`; header and `--help` say how; backend venv; package `stack_app/`): uploads AMI meetings through a RUNNING stack's API with an optional per-file model, records transcripts, stage timings, RTFx, card memory and resident models; `t15` runs live sessions (`ot-live-sim`) beside a batch background; the stack is named with `--fresh`/`--project` (resolved by `scripts/lib/stack_target.py`) or four overrides. A wave run on GPU 1 under the host lock; the pure logic is unit-tested (`backend/tests/unit/tooling/test_stack_app_runs.py`).
- **OpenAPI schema snapshot** (issue #798 step 1) — `generate-openapi.py --write` regenerates
  `backend/openapi.json`; `--check` (no default — the flag is mutually-exclusive-required)
  verifies it is current, which is what CI's `backend-tests` job runs as its
  "OpenAPI snapshot is current" step, right after `Verify app imports`. Any change to a
  request/response schema needs `backend/venv/bin/python scripts/build/generate-openapi.py --write`
  before committing, or CI fails. The venv is 3.12, CI is 3.13 — verified byte-identical output
  at current pins. `info.version` is normalized to a fixed sentinel so a release version bump
  alone never causes drift.
- **Platform access matrix** (issue #1281) — `generate-platform-access-matrix.py --write|--check`
  (backend venv; imports `app`) writes `docs/security/platform-access-matrix.tsv` from the route
  table and an AST scan via `backend/tests/fixtures/platform_access_matrix.py`. The same comparison
  runs as `backend/tests/unit/auth/test_platform_access_matrix.py`; read the diff of a regenerated file, a new
  row is a new way for platform staff to reach a tenant.
- **Docs generated from code** (issue #1230) — `generate-pipeline-docs.py --write|--check`
  (backend venv; imports `app`) writes the Deployment variants page's three partials under
  `docs-site/docs/installation/_generated/` from `docker-build-push.sh list-platforms`,
  `security-scan.sh list-repos`, the ASR catalog and `resolve_pipeline_plan`; CI's backend job
  runs `--check`. `scripts/guards/check-architecture-diagram-drift.py` (stdlib, `--selftest`) compares each
  `/architecture` render's `spec-sha256` stamp, written by `scripts/build/generate-architecture-diagrams.sh`,
  with its spec; it is a pre-commit hook. Both are pinned by unit tests; see
  `docs-site/CLAUDE.md`.
- **Document export timing** (issue #1278) — `scripts/bench/bench-transcript-document.py` renders N hours of
  synthetic speech to PDF/DOCX and prints wall time, peak RSS, pages and size. MANUAL ONLY, never a
  test (a wall-clock budget is a flaky gate); run it on a quiet host, ideally inside the backend
  image where the real fonts live (`--font-dir` otherwise).
- **Backend pytest from any worktree, no dev stack** — `run-backend-tests.sh --throwaway-db [--keep] <pytest args>` (engine: `scripts/lib/throwaway-pg.sh`, the only one): throwaway branch-migrated postgres on a free loopback port, removed on any exit; a venv-less worktree borrows the main checkout's. Details: `backend/tests/notes/db-tests-without-stack.md`. `OPENTR_NO_ENV_LINK=1` stops opentr.sh symlinking the main checkout's `.env` into a worktree (the test conftest and `backend/tests/unit/support/_shell_extract.py` export it); `start|reset ... --dry-run` (incl. `--fresh`) writes nothing and prints the `.fresh/` files it would write.
- **Quick dev-cycle check** — `run-dev-tests.sh --full` (or `--fast`/`--backend-only`/`--e2e-only`/`--frontend-only`): chains the backend gate, e2e and the frontend check, auto-starting the overlays each phase needs. Full flag table, overlay reconciliation and the `run-backend-tests.sh --summary` runs-no-tests warning: `scripts/notes/dev-test-gate.md` (also: test-runner artifacts are per checkout, `/tmp/ot-backend-tests/<hash>/`).
- **Pre-merge gate** — `scripts/test/run-integration-tests.sh` (`--coverage --e2e-smoke --search-quality --cleanup`).
  Runs the Unit/API suite, then the security suites **once** under `FIPS_MODE=true`, then
  `-m integration`, then `-m gpu`, then **model-vs-schema drift**
  (`RUN_SCHEMA_DRIFT_TESTS=true tests/unit/tooling/test_schema_drift.py`), then the dependency-parity,
  session-lifetime, collection-determinism and mutation-ratchet phases. The drift phase's
  variable used to be set in exactly ONE place — the release pipeline's `schema-drift`
  criterion, at severity `warn` — so the check never ran pre-merge at all, and its warn
  justification ("4 known pre-existing offenders") was stale.
  ⚠️ **There is no `GATES` array and no `GATED_FILES` run any more, and re-adding either is a
  regression.** This bullet used to explain that the drift file was deliberately kept out of
  `GATES`; that reasoning is void because the array is gone. It exported seven `RUN_*`
  variables that **no test read** — the module-level `skipif` gates had been deleted from all
  eight security suites and the array was left behind, so a phase named "Gated security
  suites" set variables that changed nothing. The **FIPS-off** half went with it: with no
  gates those files are ordinary members of the Unit/API suite, and that phase re-ran, byte
  for byte, tests phase 1 had just run. Measured on the 2026-09-07 gate's own junit artifacts:
  all **394** ids in `gated-fips-off.xml` also appear in `unit.xml`, **0 missing**. The
  `FIPS_MODE=true` pass stays — `backend/app/core/config.py` reads that at import, so it is a real
  claim. `backend/tests/unit/tooling/test_gate_run_env_vars_are_live.py` now fails on any `RUN_*` a
  gate script sets that no test reads through a **live** expression; its predecessor
  `test_gated_files_all_have_gates.py` is **deleted**, because it substring-matched the
  variable name over the whole file and every one of those files still mentions its dead
  variable in a comment — a guard that could not fail, in the file written to prevent tests
  that cannot fail.
- **Engine GPU diarization tests** — `scripts/test/run-diarization-gpu-tests.sh`. The v0.8.0 engine diarizes, so
  this runs its `#[ignore]`d real-hardware cargo tests (`real_device`, `models_cuda`, `models_cpu`)
  with `--include-ignored` on one idle card (never GPU 0; `--gpu`, else `ENGINE_GPU_DEVICE_ID`, else
  1) and the speakrs models under `MODEL_CACHE_DIR`. It exits 3 (nothing measured) when models or
  `nvidia-smi` are missing, so a green run always measured something. `--smoke` runs
  `scripts/engine/engine-smoke.sh` against the stack; `--parity RUN_DIR DB` runs `./opentr.sh bench parity --family diar`.
  `backend/Dockerfile.test` now only builds the `gate` target (`scripts/lib/gate-container.sh`).
- **E2E** — `scripts/test/e2e/run-e2e.sh` (two phases: non-visual in parallel, then visual serially) and `scripts/test/e2e/run-e2e-smoke.sh`. Phase behaviour, exit codes and the zero-collected rules: `scripts/test/e2e/CLAUDE.md`.
- **Test-suite quality tooling** (issue #431) — `scripts/guards/audit-tests.py` (21 AST detectors, allowlist-gated, `--selftest`), `scripts/test/analyze-test-timing.py`, `scripts/test/run-mutation-tests.sh` and the other auditors. Every detector, allowlist rule, selftest and the mutation-harness traps: `scripts/guards/audit_tests/CLAUDE.md`. **Speed (measured 2026-11-12):** `scripts/guards/audit-tests.py` memoizes `ast.walk` per node (`scripts/guards/audit_tests/cli.py`) and scans files in a `concurrent.futures` process pool (`OT_AUDIT_WORKERS`, default `min(8, cpus)`, `1` = serial): whole `backend/tests` 128 s -> 45 s serial -> 6 s at 8 workers, findings byte-identical (`backend/tests/unit/tooling/test_audit_tests_parallel_parity.py`). `scripts/guards/check_scripts_mypy.py` / `scripts/guards/check_hidden_mypy.py` keep a per-checkout mypy cache (and, for hidden-mypy, the stripped tree, rewritten only when a file changed) under the git-ignored `.cache/ot-guards/<guard>/`, serialised by a flock: scripts-mypy 135 s -> 111 s cold -> 4 s warm, hidden-mypy 202 s -> 177 s cold -> 12 s warm, same findings. Deleting `.cache/ot-guards/` is always safe (cold run).
- **Summary-merge quality gate** — `run-summary-eval.sh --fresh NAME --arm old=@module --arm new=<file>`
  (design: "Summary-merge quality gate" in `backend/tests/eval/CLAUDE.md`; package `summary_bench/`, entry
  `scripts/bench/benchmark_summary.py`). Measures the multi-slice scope/merge rules on a real local model:
  GPU check (GPU 2 idle or exit 4; GPU 0 refused), isolated `--fresh` stack, a smoke that projects
  the matrix against the budget, then run, replay-merge, judge and report. `--dry-run` prints every
  command and runs none. The arms are JSON files OUTSIDE the repo; a results file holds only their
  SHA-256 and length. A verdict of `VOID` (missing cell, arm never applied, sabotage control not
  caught, A/A control tripped) means the numbers must not be read. `run-dev-tests.sh
  --with-summary-eval` runs only its smoke wiring check.
- **Fake providers** — `scripts/test/mock-llm-server.py`: OpenAI-compatible server so chat/AI features work
  without a GPU or API key. Run it via `./opentr.sh start dev --with-mock-llm` (compose
  service `mock-llm`, in-network `http://mock-llm:5199/v1`) rather than by hand — a bare
  host process binds 5199 and then blocks the container. Scenario models (`mock-echo`,
  `mock-empty`, `mock-error`, `mock-slow`) drive the app's real error paths; fixtures and
  the full table are in `backend/tests/CLAUDE.md`.
  `scripts/test/mock-asr-server.py`: a stdlib Gladia API v2 stand-in so cloud-ASR features (and the whole
  `--lite` deployment shape) work without a vendor account. Run via
  `./opentr.sh start dev --with-mock-asr` (compose service `mock-asr`, in-network
  `http://mock-asr:5198`) — never by hand, same bind-port hazard as the LLM mock. Scenario
  models (`ok`/`error`/`malformed`/`upload-reject`) select via `?scenario=` on the request or
  the `MOCK_ASR_SCENARIO` env var at server start; fixtures and the full table are in
  `backend/tests/CLAUDE.md`.
- **Frontend gate** — `scripts/dev/frontend-check.sh`: `npm ci` → `svelte-kit sync` → ESLint → i18n parity → svelte-check →
  vitest → frontend test-auditor self-test + audit → vite build. Also the pre-commit hook (`files: ^frontend/src/`) and the `/fix-frontend` command.
  **Two hooks, not one, since issue #688**: `frontend-check` runs it with `--check-only` at
  commit stage (the `vite build` — whose `prebuild` downloads fonts and shells out to
  `docker buildx` for the FFmpeg.wasm core — measured 91.8 s of a 328 s whole-tree run), and
  `frontend-build` runs it in full at **pre-push**. On a PR that hook is the only `vite build`
  in CI at all, so `.github/workflows/pre-commit.yml` invokes both stages; see
  `backend/tests/unit/tooling/test_precommit_stage_ci_parity.py`. It is also CI's only frontend suite run
  (the required "Frontend Unit Tests (Vitest)" job just reports that leg), and it passes
  `--no-eslint` because `guard-eslint-ratchet` lints the same tree in the same stage
  (`backend/tests/unit/tooling/test_superseded_hook_skips.py`, `WIDENED`).
- **Requirements resolve check** — `check-requirements-resolve.py [--only FILE]` (a variant named in `--only` also pulls in requirements.txt, the drift reference): `pip install --dry-run` of requirements.txt, -nodeps (`--no-deps`), -dev, -lite and -ci, failing on ResolutionImpossible and on any package lite/CI/dev resolve at a different version than prod (CI job `Requirements resolve`; run with the images' Python 3.13; ~5 min, needs network; offline logic in `backend/tests/unit/tooling/test_check_requirements_resolve.py`).
- **Prometheus rules check** — `scripts/guards/check-prometheus-rules.sh` (issue #791). Runs `promtool check config`/`check rules`/`test rules` and `amtool check-config` in the digest-pinned images read from `deploy/compose/services/docker-compose.monitoring.yml` (the single home of the pins), network off. Needs Docker; CI runs it in the always-run pre-commit job. Rules: `deploy/monitoring/prometheus/rules/`, their unit tests: `deploy/monitoring/prometheus/tests/`.
- **mypy hook negative control** — `mypy-hook-negative-control.sh [--ref REF]` (issue #1271). Builds a
  throwaway repo from `git archive REF` under an `ot-redcheck.` temp dir, drops
  `scripts/guards/mypy_negative_control_fixture.py.txt` into it as `backend/app/zz_mypy_negative_control.py`, runs the
  REAL mypy hook on that one file, and requires every `# EXPECT: <code>` line to come back as
  `error ... [<code>]`. Exit 0 = `caught 3/3`; 1 = a control was NOT caught (the hook cannot see pydantic's
  or requests' own types); 2 = misuse. It never touches the checkout it runs from, so it is safe beside
  other writers. Red proof: `--ref <commit before the hook was aligned>` reports 0/3 and exits 1. CI runs it
  (`.github/workflows/pre-commit.yml`). The fixture has a `.txt` suffix so no hook or test collector sees it.
  The static half is `backend/tests/unit/tooling/test_precommit_mypy_env_parity.py`.
- **NeMo parity references** — `nemo-parity-refs.sh fetch-data|setup|smoke|run --gpu N|env`
  (header and `--help` say how): LibriSpeech test-clean (OpenSLR SLR12, checksummed) and scriptrs'
  pinned NeMo uv lock in a digest-pinned uv container, then `dump_ref.py` (110M) and `stream_ref.py`
  (Nemotron EN and 3.5) on one explicit card; `env` prints the variables the parity tests read.
  Work dir `<main checkout>/.claude/tmp/nemo-refs`. Tests: `backend/tests/unit/tooling/test_nemo_parity_refs_script.py`.
- **Publish images** — `scripts/build/docker-build-push.sh`; prefer the skill at `.claude/skills/docker-build-push/SKILL.md`.
- **Model provisioning** — `download-models.sh [cache-dir]` is engine-only (v0.8.0 has no Python ML pipeline, so there is no WhisperX, PyAnnote, wav2vec2, sentence-transformers, redaction or diar-native download left). It runs (1) `download_engine_models`: one-shot containers of the engine image run `models list`, then `models pull` for every set, `models convert` for every set (a no-op unless the manifest lists `[[sets.<n>.converted]]`: GLiNER-PII's pickle becomes the pinned safetensors, in Rust, no torch), `models export-whisper` for each `<model>-native` set, and `models verify`, which writes the marker the engine reads at start; a set that does not verify fails the run. `resolve_engine_image` picks the image like the compose files (`OT_ENGINE_IMAGE`, else `davidamacey/opentranscribe-engine:<OT_IMAGE_TAG>`, else the local `opentranscribe-engine:dev`); `OT_ENGINE_MODELS=false` skips the engine step. (2) `download_nltk_corpora`: the backend image runs `scripts/ops/download-models.py`, which fetches the one NLTK data package left, `punkt_tab` (plain data the engine's Punkt port reads; pinned by sha256; no NLTK package is installed). It never prompts and needs no Hugging Face token (every set is ungated); a re-run resumes because `pull` keeps files already on disk with the pinned hash. The model library's **Install** runs the same library steps for one set inside the serving engine (`AdminService.InstallModelSet`, `engine/crates/ot-engine-server/src/models/install.rs`: pull, convert, `export_provisioned`, verify), so the CLI and the UI share one implementation. `scripts/ops/download-models.py` keeps its historical name and writes `punkt_tab` into `$NLTK_DATA`. Its logic lives in `scripts/ops/model_download/` (`nltk`, `ui`); every container that runs it must mount the package beside the script (`-v scripts/ops/model_download:/app/model_download`), and every file must be in `release-manifest.txt` (`backend/tests/unit/tooling/test_release_manifest.py` globs it). `scripts/dev/cleanup-test-data.py` is likewise an entry over `scripts/dev/cleanup_test_data/`; `.gitignore` has a negation for it because `*_data/` would otherwise hide the package from git and from the ruff guards.
- **Model backup** — `models-backup.py --dest DIR [--sets a,b] [--dry-run]` (header and `--help` say how): rsync (nice/ionice, incremental, never deletes) of the engine cache's verified sets to `<dest>/<set>/<revision>/`, sha256-verified against `engine/models/manifest.toml` (exit 1 on any mismatch), one `MODEL_CARD.md` per set and a `README.md` table; secrets (`token`, `*.key`, `*.pem`, `.env*`) are never copied and `models/huggingface` is never read. Re-run it to add later precision exports (`*-i8`). Tests: `backend/tests/unit/tooling/test_models_backup.py`.
- **Models** — `scripts/ops/fix-model-permissions.sh` chowns the cache to **`$CONTAINER_UID_GID`** (`scripts/lib/common.sh`,
  default **1000:999**) — `appuser` is `useradd -u 1000` but `groupadd -r`, so its GID is 999,
  not 1000 (issue #580). Never hardcode `1000:1000` in a new chown. `1000:999` has no static
  source of truth — `Dockerfile.prod` uses `groupadd -r` with no GID pin, so the GID is
  whatever the base image leaves free. `backend/tests/integration/test_chown_scripts_real_tree.py`
  derives it from the built image; a base-image bump that moves it fails there.
- **Fixtures** — `scripts/dev/seed-fresh-deployment.sh`, `scripts/test/setup-watch-source-test-data.sh`, `scripts/test/test-watch-e2e.sh`.
  ⚠️ `scripts/dev/seed-fresh-deployment.sh` is **idempotent per file** (#1238): it lists the deployment and
  uploads only absent files, matching on the stored `title` + extension (the stored `filename` is
  sanitized and differs from the on-disk name for ~1 in 4 corpus files), and uploads nothing if the
  listing fails. `--manifest` prints `# source: …` then `<name><TAB><bytes>`, no network call.
  It does **not** seed visual baselines (#43, the images are public): `scripts/test/e2e/update-visual-baselines.sh`
  imports the neutral demo-bundle slice in `scripts/test/e2e/visual-seed-corpus.json` (`scripts/lib/visual-seed-corpus.sh`)
  and refuses unless the library equals it exactly. `opentr.sh fresh-destroy <name> --yes` exists for
  non-tty callers; without it EOF at the prompt now fails (it used to "cancel" with exit 0). The
  wrapper's `--destroy`/`--rebuild` verify the project's volumes are gone rather than trust that exit
  status.
- **Release rehearsals** — `release-tests/`: `scripts/release-tests/test-fresh-install.sh`, `scripts/release-tests/test-upgrade.sh`, `scripts/release-tests/test-lite-mode.sh`, `scripts/release-tests/test-cold-model-download.sh`. Scenarios, phases, guardrails, the `set -e` trap and the harness self-tests: `scripts/release-tests/CLAUDE.md`.
- **Cutting a release** — `scripts/release/release.sh` is the ONLY entry point; never hand-run `git tag` / `docker push` / `gh release`. Stage contracts, the ledger, criteria wiring and overrides: `scripts/release/CLAUDE.md`.
- **Security scan fails closed (E-6, #795)** — `security-scan.sh` runs each scanner as the left side of `|| rc=$?`, where `set -e` is
  inert, so every scanner call is checked by hand: `scan_trivy` (`scripts/lib/scan-trivy.sh`), `scan_grype` and `generate_sbom` delete the previous report
  first, return `EXIT_COULD_NOT_SCAN` (2) when the tool fails, and read counts only through `scripts/lib/scan-verdict.sh`'s
  `scan_report_count` (a missing, empty or wrong-shaped report is 2, never a clean 0). The stage collector scores a tool status of
  0 clean, 1 findings, anything else could-not-scan. Self-test: the "scanner that failed" section of
  `scripts/test/selftests/test-scan-not-a-pass.sh` (stubbed scanners, no Docker).
- **Install-path gate** — `scripts/guards/verify-install-paths.sh` (issue #683): the only check that compares the scripts at the tip against the published releases. Details: `scripts/release/CLAUDE.md`.
- **Image hygiene** — `check-image-hygiene.sh <image>...` (exit 0 clean / 1 found / 2 could not
  check). Reads the image via `docker create --pull never` + `docker export | tar -t` (never runs
  it, removes only the container it created, never pulls or removes images) and matches the
  `--list-patterns` denylist at any depth under the image's payload roots: `/app` (backend, lite), `/usr/share/nginx/html` (frontend, docs), and for every engine image (repositories read from `security-scan.sh list-repos`, components `engine*`) `/opt`, `/usr/local/bin`, `/var/lib/ot-engine`, `/scratch`. An image none of whose roots exist is exit 2, never clean. The release
  `scan` stage runs it per leg tag (`images-carry-no-dev-artifacts`). Its denylist is also what
  `backend/.dockerignore` must exclude with `**/` rules: `backend/tests/unit/tooling/test_image_hygiene.py` checks every
  depth and fails on a redundant rule, and `backend/tests/integration/test_image_hygiene_real_docker.py`
  cross-checks the ignore file against a real BuildKit context.
- **Live docs check** — `scripts/guards/check-docs-live.py` (stdlib only; exit 0 ok / 1 a check failed / 3 site unreachable).
  Proves https://docs.opentranscribe.app/ matches the checkout: version badge vs `VERSION`, newest blog post
  (by filename date) and newest `operations/upgrading-to-X-Y-Z` page reachable, key pages from
  `sidebars.ts` (comments stripped, file must exist), sitemap, and freshness (Last-Modified, or the last
  successful deploy run with `--use-gh`) against the last commit touching `docs-site/` or `VERSION`.
  Inside `--grace-minutes` (90) a stale site is `PENDING`, not a failure. `--wait-seconds` retries for Pages
  cache lag. Run by `.github/workflows/docs-live-check.yml`; tests drive it against a local `http.server`
  (`backend/tests/unit/tooling/test_check_docs_live.py`). It is a release closing step (`.claude/skills/release/SKILL.md`).
- **Release gates** — `scripts/guards/check-schema-drift.py` (model-vs-schema, report-first),
  `scripts/guards/validate-deployments.sh` (~20 compose permutations in ~15 s),
  `scripts/release/check-version-consistency.py` (the six version sources + Alembic single head), `scripts/security/dependency-audit.py` (npm/pip/cargo advisories in the locked tree; PR workflow, weekly scan and release `verify`; exceptions only in `security/dependency-audit-allowlist.yaml` with expiry; exit 3 = could not run).
- **PKI** — `pki/`: `scripts/ops/pki/setup-test-pki.sh`, `scripts/ops/pki/generate-test-env.sh`, `scripts/ops/pki/run-pki-e2e-leg.sh`; the gitignored `test-certs/` holds private keys. Details: `scripts/ops/pki/CLAUDE.md`.
- **`scripts/lib/common.sh`** is sourced by both front ends (`opentr.sh`, `opentranscribe.sh`) and owns `backup_database` / `restore_database` (`opentr.sh backup|restore [--fresh <name>]` go through `backup_restore_run`, which reuses `restart_resolve_target` and exports `COMPOSE_PROJECT_NAME`; unknown flags error). `logs`/`shell` take `--fresh` via `service_cmd_run`; `remove`, `purge`, `health`, `healthcheck-all`, `build` refuse every argument via `reject_args` (`remove --fresh x` used to wipe the live volumes); every `$VAR` in `opentr.sh` + `scripts/lib/common.sh` must be defaulted. It also owns `compose_run_migrate`: any path that starts the API without `up`'s `depends_on` (`up --no-deps`; never `compose start`, which fails once the tidy-up removed `migrate`) must call it first, because the prod API does not migrate itself (`docs/design/migrate_job_plan.md`). `verify_stack_health` treats an exited-0 container with restart policy `no` (the `migrate` one-shot) as done, not broken. Once a start is healthy, both managers call `ot_remove_finished_oneshots`: each one-shot (resolved config `restart: "no"`) that exited 0 has its log appended to `logs/<service>.log` (opentr.sh: `logs/<project>/`) and is `compose rm`-ed; a failed or running one is kept; `OT_KEEP_ONESHOT_CONTAINERS=true` keeps all (`backend/tests/unit/tooling/test_oneshot_container_cleanup.py`). Details, restore primitives (#599/#600) and the guard's false-positive cases: `scripts/notes/common-sh.md`.
## Fresh deployments (`opentr.sh --fresh`, state in `.fresh/`)

The mechanics (state files, port offset, aux overlay isolation under `--fresh`, issue #347) are in `scripts/notes/fresh-deployments.md`. Root `CLAUDE.md` carries the rule. Resolving and asserting a stack (labels, observed ports, exit codes 20-28, `prepare`): `scripts/notes/stack-target.md`; never resolve by name or port arithmetic.
## Scale and query performance testing

Seed a large synthetic dataset into a local isolated `--fresh` stack, drive the real endpoints,
replay the hot statements under `EXPLAIN`, and keep the fix honest with a regression check. Never
the dev stack: the seed tool and the driver refuse its ports. Method and traps:
`docs-site/docs/developer-guide/performance-testing.md`.

```bash
./opentr.sh start dev --fresh perf1337 --port-offset 300            # isolated stack (backend :5474, Postgres :5476)
./scripts/bench/seed-query-review.sh --fresh perf1337                      # default shape: 100k files, 1M speakers, 10M segments (~30 min)
./scripts/bench/seed-query-review.sh --fresh perf1337 --files 1000 --users 50 --segments-per-file 10   # quick run
docker exec "$PG" pg_dump -U postgres -Fc -d opentranscribe > ${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/perf/seed-perf1337.dump   # snapshot
docker exec -i "$PG" pg_restore -U postgres -d opentranscribe --clean --if-exists < ${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/perf/seed-perf1337.dump   # restore, then ANALYZE
scripts/bench/perf/query-review/drive.py run --check-routes --base-url http://localhost:5474
scripts/bench/perf/query-review/drive.py run --base-url http://localhost:5474 --out <run dir> --repeat 20
scripts/bench/perf/query-review/drive.py summarise --calls <run dir>/calls.csv --access-log <run dir>/access.log > <run dir>/driver.csv
PG=<fresh postgres container> scripts/bench/perf/query-review/explain.sh <run-id> [id ...]
```

- `seed-query-review.sh` wraps `python -m app.scripts.scale_dataset seed-rows` (`backend/app/scripts/scale_dataset/`);
  `./opentr.sh scale-data <subcommand> --fresh NAME` (`scripts/bench/scale-data.sh`) runs the rest of that package:
  `plan`, `seed-synthetic`, `seed-export`, `build`, `verify`, `snapshot`, `restore`, `reset-run`, `clean`
  (the fast-built multi-user dataset; `scripts/bench/perf/load/README.md`, "The fast-built dataset"); identities `perf-1@loadtest.invalid` (admin), `perf-2@...` (heavy), `perf-3@...`, password `loadtest-password`.
- `scripts/bench/perf/query-review/queries/<id>.sql` are the replayable statements (`<id>.after.sql` is the
  rewrite, `C1`-`C3` are controls that must not move more than 15% between runs, `queries/setup/<id>.sql`
  runs first inside the same rolled-back transaction). `backend/tests/unit/tooling/test_query_review_sql_files.py`
  plans every one against the current schema.
- Enable `pg_stat_statements`/`auto_explain` with an UNQUOTED
  `ALTER SYSTEM SET shared_preload_libraries = pg_stat_statements, auto_explain;` (quoted, Postgres will not start).
- Concurrent users: `scripts/bench/perf/load/run.sh --fresh NAME --profile smoke|steady|ramp|spike|soak|pipeline|knee|waves|herd|hot-file|egress|leak|soak-8h|soak-24h
  [--mix mixed|read-only|mixed-gpu]` (Locust from its own venv, `LOCUST=...`; sampler + summary with a
  pass/fail verdict from `thresholds.toml`), same seed plus `--waveform-pm 1000`, same `--fresh`-only guard,
  stack started `--with-mock-llm`; runbook in `scripts/bench/perf/load/README.md`; side tools in `scripts/bench/perf/load/tools/` (chain/run_profile/pg_probe/report_table/build_snapshot). `backend/tests/unit/test_load_*.py`
  check requests vs `backend/openapi.json`, group coverage, cleanup, profiles, seed needs. Realistic roles: `personas_roles.py`; exporters via `COMPOSE_PROFILES=load-monitoring` + `--with-monitoring`; soak-8h/24h are ready, not routinely run.
- Regression checks use `backend/tests/fixtures/query_budget.py` (`count_statements`): assert the statement count is
  EQUAL at two row counts (for example 2 and 12) with a control that the response held both, never a ceiling.
  Prove each check red on a `git archive HEAD` tree first.

## docker-build-push.sh

The tag grammar (capability in the repository, restated in the tag, issue #680), the platform table and the build/push traps: `scripts/notes/docker-build-push.md`. Ask `./scripts/build/docker-build-push.sh list-platforms` for the platform set; never transcribe it.
### `80-publish.sh`

`80-publish.sh` pushes the BUILT legs and never builds; its manifest gate has two document shapes and three exit codes. Both: `scripts/release/CLAUDE.md`.
## DESTRUCTIVE — never run casually

- `cleanup-test-users.py` — `DELETE FROM "user"`; dry-run unless `--execute`. Targets
  `POSTGRES_HOST`/`POSTGRES_PORT` (env var, or `.env` fallback for the port only — `POSTGRES_HOST`
  is env-var-only, see the script's `_host_setting` docstring for why), never the orphaned
  `POSTGRES_TEST_PORT` name that appeared nowhere else in the repo before issue #601 and always
  silently resolved to the live dev stack's port (5176) regardless of what an operator intended
  to target. Prints `Target: <user>@<host>:<port>/<db>` as the first line of every run — check it
  before trusting `--execute`. A candidate blocked by a leftover child row (`tag`/`task`/
  `comment`/`collection`/`speaker`/`speaker_profile`/`speaker_collection`.`user_id`, all
  `ON DELETE NO ACTION`) is reported and skipped, not fatal to the batch — exit code 1 if
  anything was blocked. `ORPHAN_PATTERNS` is now split into `ORPHAN_PATTERNS_UNAMBIGUOUS`
  (10 patterns — `-e2e-`-infix or RFC 2606 `.invalid`, no human types these) and
  `ORPHAN_PATTERNS_REVIEW` (8 patterns — `testuser_%`, `test-%@example.com`, plausible
  hand-created accounts); `ORPHAN_PATTERNS` stays the union so existing callers/tests are
  unchanged. `--execute-unambiguous` deletes only the unambiguous tier; `--execute` deletes
  both, same as before.
- `cleanup-test-data.py` (issue #629) — the sibling sweep for everything `cleanup-test-users.py`
  never touched: orphaned test-uploaded media, collections, tags, watch sources, speaker
  profiles, and chat conversations. It is the ONE entry point — it shells out to
  `cleanup-test-users.py` (same subprocess idiom `run-integration-tests.sh` uses) for the
  user/LLM-config plane rather than duplicating that logic, and runs it LAST, after every
  other sweep, because clearing a corpus-owning test user's files/collections/tags first is
  what lets that user finally become deletable (`classify()`'s "owns files -> never a
  candidate" rule otherwise makes an owner permanently unsweepable).
  - **Media cannot be swept with SQL.** Child rows reference `media_file.id` with
    `ON DELETE NO ACTION`, and MinIO objects + OpenSearch documents are unreachable from
    Postgres at all — the only correct destroyer is `purge_media_file()`
    (`backend/app/services/files/file_cleanup_service.py`), reached via `DELETE /api/files/{uuid}`
    (falling back to `/force`). So every Tier A resource type here is deleted over the HTTP
    API, never direct SQL, even where a table has no external-store problem of its own —
    consistency, and so each resource's own cascade/embedding cleanup always runs.
  - **Tier A (unambiguous) vs Tier B (review), same risk-asymmetry reasoning as
    `cleanup-test-users.py`'s split**: a wrongly-deleted media file is annoying; a
    wrongly-deleted collection/tag/watch-source/speaker-profile/conversation is the same
    category of annoying. `--execute-unambiguous` selects Tier A only (matched by a
    registered filename/name/title PREFIX plus an 8-hex-char uniquifier — never a bare
    prefix, so `e2e-tag-notes` a human typed by hand survives); `--execute` adds Tier B
    (currently none defined for this script — every registered signature here is
    unambiguous by construction).
  - **Liveness cutoff, not a name-embedded seed** (`scripts/test/testrun-registry.sh`): every
    candidate table already carries a creation timestamp, so a row created by a
    CONCURRENTLY LIVE run is protected by comparing its timestamp against
    `min(started_at)` across every currently-held `.testruns/*.lock` flock marker — a
    crashed run's leftovers wait for other live runs to finish before being swept, never
    destroyed while something might still be using them.
  - Admin credentials from `E2E_ADMIN_EMAIL`/`E2E_ADMIN_PASSWORD`, defaulting to the
    documented dev pair. Logs itself out when done (`POST /api/auth/logout`) so the tool
    does not itself contribute to the `refresh_token` leak tracked in issue #633.
  - Degrades rather than blocks: an unreachable backend skips the whole API plane with a
    loud warning (DB-only planes — the `cleanup-test-users.py` subprocess — still run) and
    the process exits non-zero, so `run-integration-tests.sh`/`e2e/run-e2e.sh`'s
    `|| sweep_rc=$?` guard is what keeps a sweep failure from blocking the actual test run.
  - **Store planes (issue #1195)** — `scripts/lib/test_artifact_sweep.py`: throwaway
    OpenSearch indexes + ingest pipelines (Tier A when EMPTY, Tier B with documents), test
    buckets and test-keyed objects in the media/cache buckets, scratch Postgres databases
    (`ot_<word>_test`, Tier B, never with an open connection), `/tmp` and `.claude/tmp` trees of this user, and
    labelled throwaway docker containers/networks (Tier B only — `throwaway_pg.py` records why
    a container is never removed automatically). A name must FULLY match a registered shape
    ending in the fixture's uniquifier; the protected list (production indexes, `.`-prefixed
    system indexes, configured buckets, the target and system databases) is checked first and
    again at the point of deletion. Orphan `profile_<uuid>` speaker docs are reported, never
    deleted (Tier C). `--planes records,indexes,...` selects; the integration test of the row
    sweep runs `--planes records` so it never touches the host's real stores.
  - **Injected corpora and benchmark uploads (#1222)**: the records plane also finds media whose
    `metadata_important.rag_eval.seed` fully matches `INJECTED_TEST_SEED_SHAPE` (the seeds the
    TEST suites mint; never the canonical empty seed or an operator seed) and
    `bench-parallel-<hex8>.<ext>` (standalone `benchmark_parallel.py --upload`, which also deletes
    its own uploads unless `--keep-uploads`). Both are deleted over the API, so they end in
    `purge_media_file`, the same destroyer as `python -m app.scripts.corpus_injection --purge`
    (`inject-eval-corpus.sh ... --purge --dry-run|--yes`). An operator's corpus is removed with
    that command, never by the sweep.
  - **Rows owned by another test user (#1237)**: every record delete runs as the admin, who is
    403 on someone else's speaker profile, so a leaked `delres-e2e-<hex8>@example.com` account's
    rows could never go and kept the account `BLOCKED`. A candidate whose owner FULLY matches a
    registered test-user shape (`cleanup-test-users.py`'s `ORPHAN_PATTERNS_UNAMBIGUOUS`; the
    review tier only under `--execute`), predates the liveness cutoff and is not in its keep-list
    is now removed by deleting the owner via `DELETE /api/admin/users/{uuid}` (cascade + storage
    purge) before the per-record deletes. Every failed delete prints `HTTP <status> <reason>:
    <detail>`. `_delete_owners` sits behind the same `effective_execute` guard as
    `_delete_candidates` (AST-scanned). A registered owner that no candidate names but a row
    nobody named still blocks (a `litemode-` account holding the collection auto-labelling made,
    reported `BLOCKED (collection.user_id)` by `cleanup-test-users.py`) is removed the same way
    (`find_blocked_test_owners`, D-032).
  - **Stack scoping**: the store planes exit 2 when the EXPORTED `POSTGRES_PORT`/
    `OPENSEARCH_PORT`/`MINIO_PORT` resolve to different stacks (base + one `--port-offset`),
    which is the "exported one port, forgot another" accident. `.env`/default values are one
    stack by construction and never trip it.
  - **`--min-age-minutes N`** lowers the cutoff further: nothing younger is ever touched.
- `cleanup-test-leftovers.sh` (`./opentr.sh test-cleanup`, issue #1195) — the unattended
  wrapper. `--project <compose-project>` or `--fresh <name>` is REQUIRED (it lists candidates
  and refuses otherwise); every port, credential and bucket name is read from that project's
  own containers, selected by `com.docker.compose.project`. Runs ONLY the Tier A sweep with an
  age floor (`--min-age-minutes`, default 30). Modes: `--once` (default), `--background
  [--interval-minutes N]`, `--status`, `--stop`, plus `--dry-run`. State in
  `.test-cleanup/<project>.{log,pid,lock}` (`OT_TEST_CLEANUP_DIR`): one summary paragraph per
  pass in the log, a lock so passes never overlap, a pid file so a project has one loop.
  `--stop` checks `/proc/<pid>/cmdline` names this script's loop for this project and sends a
  plain TERM to that pid only — never pkill/kill -9; a pass in progress finishes first.

  ```bash
  ./opentr.sh test-cleanup --fresh v060 --dry-run          # what a pass would remove
  ./opentr.sh test-cleanup --fresh v060                    # one Tier A pass now
  ./opentr.sh test-cleanup --fresh v060 --background --interval-minutes 60
  ./opentr.sh test-cleanup --fresh v060 --status           # running? last pass summary
  ./opentr.sh test-cleanup --fresh v060 --stop
  ```
- **End-of-run sweep** — `lib/test-data-sweep.sh`: `run-integration-tests.sh` and
  `e2e/run-e2e.sh` call `tds_sweep_at_exit`, which runs the Tier A sweep from an EXIT trap
  (so after a failed phase, a `set -e` abort, Ctrl-C or TERM), ends the run's own liveness
  marker first (`testrun_end`) so its own leftovers are not protected by its own start time,
  and never changes the exit code. `run-dev-tests.sh` sweeps ONCE after all phases
  (`tds_own_end_sweep_for_children` exports `OT_TEST_DATA_SWEEP_AT_EXIT=parent`, which the
  wrapped scripts honour) and owns the single EXIT trap that also stops a `--with-llm-test`
  vLLM it started and the overlays. ⚠️ A second top-level `trap ... EXIT` in any of these
  scripts silently replaces the sweep — `unit/tooling/test_test_data_sweep_at_exit.py` fails on one.
- `testrun-registry.sh` — not itself destructive (it only ever creates a lock file under
  `.testruns/`), but is the liveness mechanism `cleanup-test-data.py`'s safety argument
  depends on. `testrun_begin` opens a marker file, takes `flock -n` on it, and holds the fd
  for the rest of the CALLING PROCESS's life — released automatically (by the kernel) on
  exit, including SIGKILL/OOM/reboot, so a crashed run cannot be mistaken for a still-live
  one and there is no PID-reuse hazard. `TESTRUN_REGISTRY_DIR` overrides the `.testruns/`
  location — used only by the isolated-DB test proving this mechanism, never in normal use.
  The directory is the MAIN checkout's `.testruns/` (resolved through `git rev-parse
  --git-common-dir`), shared by every worktree; `backend/tests/fixtures/testrun_marker.py` (every
  pytest controller) and `cleanup-test-data.py` resolve the same path
  (`unit/tooling/test_testrun_registry_location.py`). `testrun_end` releases and removes a run's own
  marker; stale markers are pruned by the sweep's tmp plane (issue #1195).
- `pki/run-pki-e2e-leg.sh` (matrix leg `3-pki`, issue #1222, D-073) — starts the `otfresh-pki` PROD+nginx+PKI
  deployment from an isolated tree (`isolated-prod-env.sh prepare pki`: generated secrets, never the
  operator's `.env`) and removes it and the tree from one EXIT trap armed BEFORE the tree exists (INT/TERM
  exit 130/143 so the trap runs; `--keep-stack` keeps both). `unit/tooling/test_pki_leg_teardown.py` proves the
  logic with stubs and runs what the start saw through the backend's real hardened-boot check.
- `uninstall-offline-package.sh` — `docker compose down -v`, `docker rmi`, `rm -rf /opt/opentranscribe`.
- `release-tests/*` — `docker volume rm` on `opentranscribe_*` plus `rm -rf $TEST_ROOT`. They
  **require the live stack to be stopped**: they bind the standard 5173–5180 ports under the stock
  `opentranscribe-*` names and the one-liner's `opentranscribe` compose project, **by design**, so the
  run exercises exactly what a real user's install produces. `TEST_PROJECT_NAME` (`ot-reltest-*`) is a
  cleanup label namespace only, never `COMPOSE_PROJECT_NAME`. Isolation is from live *data*, not live
  *names*: `lib/guardrails.sh` refuses to start if any `opentranscribe-*` container exists (running or
  stopped) or any port is bound, rejects a `TEST_ROOT`/bind-mount under a protected path, never deletes
  the production volumes, and gates on an `I UNDERSTAND` prompt. For a stack that runs *beside* the
  live one, use `./opentr.sh start dev --fresh <name> --port-offset N` instead. (The README claimed
  hard isolation with 6173+/6273+ ports until #303 — it never worked that way.)
- `run_benchmark.py` — `docker compose down -v` on `-p otbench` only; its backend URL is the port that project
  publishes (`stack_target.resolve`). The legacy `transcribe-app` cleanup and `--no-cleanup-legacy` were removed.
- `frontend-check.sh` on failure shells out to the `claude` CLI and then `git add`s every modified file
  under `frontend/` — pass `--no-claude` if you don't want your index touched.
- Everything else writes to the **live dev stack**: benchmarks upload files and never delete them;
  `test-all-auth.sh` / `test-fedramp.sh` register real users and never clean up (that is why
  `cleanup-test-users.py` exists; `test-fedramp.sh`'s `fedramp-e2e-<ts>` account is a registered
  Tier A shape since #1195); `run-auth-e2e.sh` mutates admin auth config (restored on an exit
  trap) and stops the frontend container.

## Gotchas

- Stack must be up (`./opentr.sh start dev`) for `run-integration-tests.sh` (probes Postgres on 5176),
  `e2e/run-e2e.sh` (5173+5174), `test-watch-e2e.sh` and `speaker-profiles-backup.sh`. Others (the
  benchmarks) have **no precondition
  check** and just fail with cryptic docker errors.
- `run-integration-tests.sh --cleanup` runs `cleanup-test-users.py` in **dry-run only**; it reports,
  it does not delete.
- `__pycache__/`, `pki/test-certs/` (contains private keys), and `release-tests/.env.test-secrets` are
  gitignored but present on disk.
- Most `benchmark_*` / `vram-probe-*` / `spike-*` files are accreted one-off experiments;
  `run_benchmark.py` (via `./opentr.sh bench`) is the maintained orchestrator.

- `release-tidy.sh` (issue #1370) — dry-run by default, `--yes` acts; every deletion is delegated
  (`git branch -d`, `fresh-destroy` for `rel-*` only, `test-cleanup --project P`, `cleanup-test-data.py
  --planes tmp`, `cargo clean --target-dir` for worktree build output). It also removes old
  `ot-reltest-<kind>-*` runs (newest per kind kept) and a stale full-copy engine cache; both refuse while
  a rehearsal runs (compose project `opentranscribe` exact or `ot-reltest-*`, the release-test label, a
  held `.stack-owners/*.lock`; never a name prefix). Run it at every wave end. A failing `fresh-list
  --names` aborts with exit 1 rather than listing nothing.
