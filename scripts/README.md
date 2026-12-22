# OpenTranscribe Scripts

Build, test, release and operations tooling. Every script sits in the folder of its job; only this
file and `CLAUDE.md` live at the top (`guard-scripts-layout` keeps it so). Each script documents
itself in its header and with `--help`; the index below is generated from those headers.

| Folder | What lives there |
|---|---|
| `pipeline/` | the one entry point for the test and release pipeline (`ot-pipeline`) and its legs |
| `build/` | image, package and docs builds, and the generators of checked-in files |
| `release/`, `release-tests/` | the release pipeline (`release/release.sh`) and its rehearsals |
| `test/` | test gates and runners, mock servers, smoke checks and e2e drivers |
| `dev/` | developer tools: pre-commit wrapper, lane checks, cleanup |
| `ops/` | operator scripts a deployment runs: model downloads, offline install, backups, PKI |
| `security/` | image scans, SBOM, licence and dependency audits |
| `guards/` | the ratchet guards the pre-commit hooks run, with their baselines |
| `bench/` | benchmarks and load tests |
| `engine/` | helpers for the Rust engine workspace |
| `lib/`, `cli/` | sourced shell libraries and the `opentr.sh` command modules (not run directly) |

## Where the detail is

- Which script to reach for, and the destructive-operation warnings: [CLAUDE.md](CLAUDE.md).
- Building and publishing images and the release pipeline:
  [Releasing](../docs-site/docs/developer-guide/releasing.md).
- Offline packages and installation:
  [Offline installation](../docs-site/docs/installation/offline-installation.md).
- Tests and gates: [Testing](../docs-site/docs/developer-guide/testing.md).
- Ratchet guards: [ratchet-guards notes](notes/ratchet-guards.md).

## Index

Regenerate it with `scripts/build/generate-scripts-index.py`; the `scripts-index-current` hook
fails when it is stale.

<!-- BEGIN GENERATED -->

### `scripts/bench/`

| Script | What it does |
|---|---|
| `scripts/bench/bench-transcript-document.py` | Time the DOCX / PDF transcript renderers on a synthetic recording (issue #1278). |
| `scripts/bench/bench_common.py` | Settings both benchmark packages (bench_parallel, e2e_bench) derive from the environment. |
| `scripts/bench/bench_identity.py` | Who and what produced a benchmark number: the commit, the GPU's name and its PCI bus id. |
| `scripts/bench/benchmark_concurrency_sweep.sh` | GPU concurrency sweep benchmark — OpenTranscribe |
| `scripts/bench/benchmark_concurrent_uploads.py` | Concurrent-upload contention benchmark. |
| `scripts/bench/benchmark_e2e.py` | End-to-end transcription pipeline benchmark. |
| `scripts/bench/benchmark_parallel.py` | Progressive parallel transcription benchmark. |
| `scripts/bench/benchmark_projection.py` | Database analysis and reprocessing time projection. |
| `scripts/bench/benchmark_rag.py` | Measure retrieval quality over an injected eval corpus (#403 Stage 1). |
| `scripts/bench/benchmark_router.py` | Score the query router as a classifier (#403 Stage 4, unit 1). |
| `scripts/bench/benchmark_summary.py` | Measure the multi-slice summary rules on a real model (see backend/tests/eval/CLAUDE.md). |
| `scripts/bench/benchmark_upload_baseline.py` | Self-contained client-side upload benchmark. |
| `scripts/bench/build_probe_question_set.py` | Build a stratified ``--question-set`` for :mod:`scripts.bench.probe_chat_rag` from QMSum. |
| `scripts/bench/collate_benchmark.py` | Collate per-level benchmark metrics into master tables for the whitepaper. |
| `scripts/bench/compare_baseline.py` | Compare master baseline vs branch after for the upload-speed A/B benchmark. |
| `scripts/bench/compare_probe_arms.py` | #532 (plan unit U7): compare chat-RAG probe arms and apply the pre-registered rule. |
| `scripts/bench/engine-asr-runs.py` | AMI-dev ASR rows through a running engine, one per-job model at a time, and their scores. |
| `scripts/bench/engine_metrics_snapshot.py` | Scrape an ot-engine ``/metrics`` page and turn two scrapes into ``eff.*`` efficiency values. |
| `scripts/bench/export_hypotheses.py` | Export a benchmark run's transcripts as ``ot-parity-hyp/v1`` files for the parity scorers. |
| `scripts/bench/fetch-rag-eval-data.sh` | OpenTranscribe — Tier 2 corpus fetcher for the RAG evaluation harness (issue #403) |
| `scripts/bench/inject-eval-corpus.sh` | Inject a RAG-eval corpus into a running OpenTranscribe stack — no ASR. |
| `scripts/bench/judge_chat_answers.py` | Grade probe answers with the label judge, and calibrate it against human labels (#518). |
| `scripts/bench/measure_embedding_window.py` | Measure where the DEPLOYED embedding model actually truncates. |
| `scripts/bench/overview_content_oracle.py` | #532 follow-up Phase 0 (Unit U9): the offline, no-GPU, no-LLM content oracle. |
| `scripts/bench/paper_benchmark.py` | Run a leg of the Rust engine paper's benchmark, and analyse the results. |
| `scripts/bench/parity_gate.py` | Regression gate: compare an ``ot-parity-score/v1`` file with the committed baseline. |
| `scripts/bench/playback-load-test.py` | Load test L-1: concurrent playback viewers while one transcription runs on the GPU. |
| `scripts/bench/prelim-speed.sh` | One command: the preliminary engine speed benchmark on the running dev stack. |
| `scripts/bench/prelim_speed_report.py` | Turn one ``engine_baseline3.py run`` directory into a speed report and a ledger row. |
| `scripts/bench/probe_chat_rag.py` | Live probe of the real chat-RAG HTTP path (issue #72), against a real LLM. |
| `scripts/bench/rag_corpus_agreement.py` | Do the two evaluation corpora AGREE about which retrieval change is an improvement? |
| `scripts/bench/reindex_eval_corpus.py` | Re-index an injected eval corpus through the production path, and wait for it. |
| `scripts/bench/rttm_io.py` | RTTM reading shared by the diarization DER scripts. |
| `scripts/bench/run-in-v070.sh` | Run Python inside the pinned v0.7.0 backend image: the comparison baseline for every Python-vs-Rust oracle. |
| `scripts/bench/run-summary-eval.sh` | Measure the multi-slice summary scope and merge rules on a real local model: the quality gate for any change to SECTION_SCOPE_RULES / SECTION_MERGE_RULES. |
| `scripts/bench/run_benchmark.py` | End-to-end engine-optimization benchmark orchestrator. |
| `scripts/bench/run_report.py` | A human-readable report of labelled benchmark runs: accuracy beside speed (issue #880 tooling). |
| `scripts/bench/scale-data.sh` | Build, check and reset the multi-user scale dataset on an ISOLATED --fresh stack. |
| `scripts/bench/score_asr_parity.py` | Score an engine's words against a reference: WER, cpWER, WSER and word timing (issue #880). |
| `scripts/bench/score_cluster_parity.py` | Score a speaker clustering against participant labels (plan row X-3; B-cubed, purity, ARI). |
| `scripts/bench/score_diar_parity.py` | Score an engine's speaker turns against a reference RTTM: DER (two collars) and JER (issue #880). |
| `scripts/bench/score_live_latency.py` | Score a live run: latency, label stability and committed-word stability. |
| `scripts/bench/seed-query-review.sh` | Seed the #1337 synthetic dataset (Postgres only) into an ISOLATED stack. |
| `scripts/bench/soak_corpus_manifest.py` | Pick the files of a soak or speed run from a local media corpus's manifest. |
| `scripts/bench/soak_seed_audio.py` | Seed `benchmark/test_audio/` with a tier-distributed subset of production audio. |
| `scripts/bench/stack-app-runs.py` | Drive a RUNNING OpenTranscribe stack the way a user does, and record what it did. |
| `scripts/bench/stage_timing_report.py` | Per-stage timing summary over a set of files, from the persisted stage records (#1171). |
| `scripts/bench/verify-eval-corpus-settled.py` | Block until an injected eval corpus has actually settled in OpenSearch. |
| `scripts/bench/voiceprint-short-clip-eval.sh` | FU-25 match-quality measurement: short clips cut from licence-cleared AMI meetings, diarized by speakrs from crates.io (`before`) and by speakrs with the U16 patch (`after`), each clip's voiceprint scored against the speaker's voiceprint from the whole meeting. |
| `scripts/bench/voiceprint-upgrade-rehearsal.sh` | The Wave E (v3/v4 -> community-1) upgrade rehearsal harness: gate GE as commands. |

### `scripts/build/`

| Script | What it does |
|---|---|
| `scripts/build/build-all.sh` | OpenTranscribe Complete Build Pipeline Builds Docker images, runs security scans, and creates offline package |
| `scripts/build/build-offline-package.sh` | OpenTranscribe Offline Package Builder Creates a complete offline installation package for air-gapped deployments Usage: ./scripts/build/build-offline-package.sh [version] [--local] |
| `scripts/build/docker-build-push.sh` | Docker Build and Push Script for OpenTranscribe Quick fix for pushing Docker images to Docker Hub locally |
| `scripts/build/docs-build.sh` | The docs-build pre-push hook and CI step: a Docusaurus production build of docs-site/. |
| `scripts/build/ffmpeg-cache.sh` | Seed or inspect the local BuildKit cache that keeps the ffmpeg compile stages (backend, engine). |
| `scripts/build/gen-engine-proto.sh` | Generate (or drift-check) the Python stubs of the ot-engine contract. |
| `scripts/build/generate-acknowledgements.py` | Generate the acknowledgements page and the NOTICE block from ``credits.json``, and check them. |
| `scripts/build/generate-architecture-diagrams.sh` | Regenerate the interactive architecture diagrams shown at /architecture on the docs site from their checked-in specs. |
| `scripts/build/generate-cli-reference.py` | Generate the command line reference page, and check that it is current. |
| `scripts/build/generate-engine-model-catalog.py` | Generate or verify ``engine/config/models.gen.json``, the engine's model descriptors. |
| `scripts/build/generate-env-reference.py` | Generate the environment variable reference from the code (plan 04 ENV-3). |
| `scripts/build/generate-footprints-page.py` | Generate the deployment footprints page, and check that it is current. |
| `scripts/build/generate-openapi.py` | Generate or verify the committed OpenAPI schema snapshot (issue #798, step 1). |
| `scripts/build/generate-pipeline-docs.py` | Generate or verify the docs-site tables that describe the processing pipeline (#1230). |
| `scripts/build/generate-platform-access-matrix.py` | Regenerate or verify docs/security/platform-access-matrix.tsv (issue #1281). |
| `scripts/build/generate-queue-map.py` | Generate the queue map page, and check that it and the queue wiring are current. |
| `scripts/build/generate-readme-badges.py` | Generate the badge block under the logo in ``README.md`` from values read out of the tree. |
| `scripts/build/generate-roadmap.py` | Generate docs-site/src/data/roadmap.json from GitHub issues. |
| `scripts/build/generate-scripts-index.py` | Generate the script index in ``scripts/README.md`` from each script's own header. |
| `scripts/build/generate-transcript-schema.py` | Generate or verify the published JSON Schema of the transcript export (v0.10.0, plan 11.2). |
| `scripts/build/setup-remote-builder.sh` | Remote ARM64 Builder Setup Script Configures Mac Studio (or other ARM64 machine) as a remote builder for Docker Buildx This dramatically speeds up ARM64 builds by using native compilation instead of QEMU emulation |

### `scripts/dev/`

| Script | What it does |
|---|---|
| `scripts/dev/apply-move-map.py` | Apply rows of the move ledger and keep every reference to a moved file true. |
| `scripts/dev/bulk-processing-cheatsheet.sh` | Bulk Processing Cheatsheet |
| `scripts/dev/cleanup-test-data.py` | Signature-scoped cleanup of orphaned test data (issue #629). |
| `scripts/dev/cleanup-test-leftovers.sh` | OpenTranscribe — sweep what test runs left behind, once or on a timer (issue #1195). |
| `scripts/dev/cleanup-test-users.py` | Remove orphaned test users left behind by pre-savepoint-isolation test runs. |
| `scripts/dev/docs-screenshots.sh` | docs-screenshots.sh: refresh the docs-site screenshots and the workflow GIF from a throwaway --fresh stack seeded with the demo bundle, then destroy the stack. |
| `scripts/dev/feature_inventory.py` | Feature-parity inventory: prove the externally visible surface is unchanged between two refs. |
| `scripts/dev/feature_inventory_backend.py` | Backend half of the feature-inventory tool (see feature_inventory.py). |
| `scripts/dev/feature_inventory_diff.py` | Diff and accept-file logic for the feature inventory (see feature_inventory.py). |
| `scripts/dev/frontend-check-selftest.sh` | Self-test for scripts/dev/frontend-check.sh (speed plan H-5: parallel steps). |
| `scripts/dev/frontend-check.sh` | Frontend Build Verification Script Runs eslint, i18n parity, svelte-check, vitest, the test-quality auditors, and vite build, with optional Claude Code auto-fix |
| `scripts/dev/lane-check.sh` | lane-check.sh: the fast whole-tree guards, in one command, before a change is handed in. |
| `scripts/dev/lane-worktree.sh` | Create, inspect and remove lane worktrees (.claude/worktrees/<lane>) that share the main checkout's dependencies. |
| `scripts/dev/link-shared-node-modules.sh` | Gives a worktree's frontend (or docs-site) the packages of another checkout's node_modules without `npm ci`. |
| `scripts/dev/orphan-check.sh` | orphan-check.sh: list orphaned or stuck processes and forgotten throwaway containers of this repo. |
| `scripts/dev/orphan_check.py` | Report (never kill) orphaned or stuck processes and throwaway containers of this repo. |
| `scripts/dev/safe-precommit-selftest.sh` | Self-test for safe-precommit.sh (issue #434). |
| `scripts/dev/safe-precommit.sh` | Concurrency guard for pre-commit (issue #434). |
| `scripts/dev/seed-fresh-deployment.sh` | seed-fresh-deployment.sh — upload a handful of SMALL media files into a freshly-started OpenTranscribe deployment via the REST API, so a brand-new isolated stack has something to look at. |
| `scripts/dev/split-module-imports.py` | Re-point every importer of a module whose names were split over several modules. |
| `scripts/dev/update-a11y-baseline.py` | Generate paste-ready lines for the a11y allowlist (backend/tests/e2e/a11y-allowlist.txt). |

### `scripts/engine/`

| Script | What it does |
|---|---|
| `scripts/engine/engine-cargo-hook.sh` | Rust gates for the engine workspace (engine/): fmt, clippy, test, doc, deny, shear. |
| `scripts/engine/engine-image-build.sh` | Build the engine image (engine/Dockerfile.prod). |
| `scripts/engine/engine-smoke.sh` | Smoke check for the Rust engine (`ot-engine`) of an already-running stack (full-test-matrix.md, Stage 2, Cycle 2C). |
| `scripts/engine/engine-spikes-gate.sh` | Rust gates for the one remaining spike (tools/engine-spikes/, spike-diar): fmt, clippy, test, doc, deny, shear. |
| `scripts/engine/engine-test-ffmpeg.sh` | Builds (once) and prints the path of the pinned FFmpeg the engine's tests run against. |
| `scripts/engine/engine_probe_rss.py` | Host memory per in-flight engine job, sampled from ``/proc`` of the engine's container. |
| `scripts/engine/engine_probes.py` | Probes of a running ot-engine: cancel latency, reattach, host memory per job, shadow diff. |
| `scripts/engine/gpu-device-order-probe.py` | Print the CUDA ordinal -> physical card mapping, WITHOUT touching any GPU. |
| `scripts/engine/kernel-builder.sh` | Runs `cargo xtask kernels ...` in the pinned kernel builder image with no network. |
| `scripts/engine/nemo-parity-refs.sh` | NeMo reference dumps for the engine's GPU parity tests, made inside a container. |

### `scripts/guards/`

| Script | What it does |
|---|---|
| `scripts/guards/audit-error-disclosure.py` | Keep stored failure text off the wire, and retry policy off stored prose (issues #786, #959). |
| `scripts/guards/audit-route-coverage.py` | Report API routes that no test references — accurately enough to act on. |
| `scripts/guards/audit-session-lifetime.py` | Find DB sessions held open across slow non-DB work. |
| `scripts/guards/audit-tests.py` | Find tests that pass whether the code works or not. |
| `scripts/guards/buf-breaking.sh` | buf breaking: the ot-engine contract (engine/proto) against the merge base of this branch. |
| `scripts/guards/check-architecture-diagram-drift.py` | Fail when a rendered architecture diagram no longer matches its spec (issue #1230). |
| `scripts/guards/check-dependency-parity.sh` | The venv and the container must install the same versions (issue #492). |
| `scripts/guards/check-docs-live.py` | Prove the LIVE docs site is current and working (stdlib only). |
| `scripts/guards/check-image-hygiene.sh` | Fail-closed check that a built image carries no developer-machine artifacts. |
| `scripts/guards/check-prometheus-rules.sh` | Validate the monitoring configuration with the same pinned images the overlay runs (issue #791). |
| `scripts/guards/check-requirements-resolve.py` | Prove every backend requirements file RESOLVES, and that the variants match prod. |
| `scripts/guards/check-schema-drift.py` | Compare the live database schema against the SQLAlchemy models. |
| `scripts/guards/check-venv-drift.py` | Report packages whose installed version differs from the exact pin in the requirements files. |
| `scripts/guards/check_actions_pinned.py` | Every GitHub Actions ``uses:`` is pinned to a full commit SHA. |
| `scripts/guards/check_api_boundary.py` | Layer-boundary ratchet: web-framework details must stay in the HTTP layer. |
| `scripts/guards/check_baseline_zero.py` | A baseline that reached zero stays at zero. |
| `scripts/guards/check_buf_lint.py` | Ratchet guard: ``buf lint`` findings over ``engine/proto`` may not grow. |
| `scripts/guards/check_cited_paths.py` | A comment that cites a repo file cites one that exists (ratchet, baselined). |
| `scripts/guards/check_doc_references.py` | Fail when a living doc names a repo path, module, root file or CLI command that does not exist. |
| `scripts/guards/check_docs_pages.py` | Docs pages ratchet: published routes keep answering, pages stay short, screen pages show a screen. |
| `scripts/guards/check_docs_vs_code.py` | Docs name only links, settings and routes that exist (ratchet, baselined). |
| `scripts/guards/check_docstring_ratchet.py` | Ratchet guard: pydocstyle (``D``) findings per file and rule may not grow. |
| `scripts/guards/check_duplicates.py` | Ratchet for duplicated code (jscpd), keyed by file. |
| `scripts/guards/check_eslint_ratchet.py` | Ratchet for frontend ESLint warnings. |
| `scripts/guards/check_file_size.py` | Pre-commit guard: keep first-party files from growing past a readable size. |
| `scripts/guards/check_gitleaks_tree.py` | Every tracked file passes gitleaks, not only the lines a commit happens to touch. |
| `scripts/guards/check_hidden_mypy.py` | Ratchet guard: what ``# type: ignore`` comments hide from mypy may not grow. |
| `scripts/guards/check_knip.py` | Ratchet guard: frontend dead code (knip) and import cycles (madge). |
| `scripts/guards/check_layout.py` | Pre-commit guard: a file belongs in the folder the layout standard names for it. |
| `scripts/guards/check_markdown_lint.py` | Ratchet guard: markdownlint findings in the tracked Markdown may not grow. |
| `scripts/guards/check_migration_safety.py` | Ratchet guard: lock-heavy, unnamed or unfrozen operations in new Alembic revisions. |
| `scripts/guards/check_move_ledgers.py` | Keep the hardening move ledgers true to the tracked tree (layout standard L5 rule 2). |
| `scripts/guards/check_naming_leaks.py` | Guard: no private identifier and no cloud-vendor name where they must not appear. |
| `scripts/guards/check_nuia_ratchet.py` | Ratchet for ``noUncheckedIndexedAccess`` errors in the frontend. |
| `scripts/guards/check_parity_ledger.py` | A deleted or renamed test needs a row in the parity ledger. |
| `scripts/guards/check_plan_coverage.py` | Ratchet guard: every SQL site of the repository layer is named by a plan test. |
| `scripts/guards/check_process_ids.py` | Pre-commit guard: no planning ids or history names in comments, docstrings or file names. |
| `scripts/guards/check_query_bounds.py` | Query-bounds ratchet: every page has a total order, every read has a bound, no query per row. |
| `scripts/guards/check_raw_env.py` | Ratchet guard: raw process-environment reads in ``backend/app``. |
| `scripts/guards/check_readme_budget.py` | Pre-commit guard: a README stays short and points to the docs site. |
| `scripts/guards/check_ruff_ratchet.py` | Guard: per-function complexity, per-file broad-except counts and rule-family counts may not grow. |
| `scripts/guards/check_scripts_mypy.py` | Ratchet guard: mypy over every Python file under ``scripts/`` may not gain errors. |
| `scripts/guards/check_shard_coverage.py` | Fail unless the CI test shards together run every test exactly once. |
| `scripts/guards/check_shell_dead_code.py` | Ratchet guard: shell dead code (ShellCheck SC2329, SC2317) may not grow. |
| `scripts/guards/check_shell_helpers.py` | Ratchet guard: logging and exit helpers defined in shell files outside ``scripts/lib/``. |
| `scripts/guards/check_sql_layer.py` | SQL-layer ratchet: statements, execution and connections live in the repository layer. |
| `scripts/guards/check_sql_lint.py` | Ratchet guard: SQLFluff findings in the tracked ``.sql`` files may not grow. |
| `scripts/guards/check_status_writes.py` | State-machine ratchet: a row's ``status`` is written by a named transition, not by ``x.status = ...``. |
| `scripts/guards/check_style_literals.py` | Ratchet guard: stylesheet literals that belong in design tokens (frontend styling layer). |
| `scripts/guards/check_stylelint_ratchet.py` | Ratchet for frontend Stylelint findings (global CSS and Svelte ``<style>`` blocks). |
| `scripts/guards/check_suppressions.py` | Ratchet guard: every suppression names a rule and says why, in every language. |
| `scripts/guards/check_svelte_unused.py` | Ratchet for unused locals, parameters and imports in ``.svelte`` files. |
| `scripts/guards/check_test_skips.py` | Rule guard: a skipped, ignored or expected-fail test must say why, and an xfail is debt. |
| `scripts/guards/check_tier_matrix.py` | Every test file and pytest marker belongs to a tier of ``scripts/guards/tiers.toml``. |
| `scripts/guards/check_unused_css.py` | Ratchet guard: global CSS classes that no frontend source references. |
| `scripts/guards/check_unused_pub.py` | Ratchet guard: a ``pub`` item of an engine library that nothing outside its library uses. |
| `scripts/guards/check_usage.py` | Ratchet guard: endpoints nothing calls or tests, and Celery tasks nothing dispatches. |
| `scripts/guards/check_vulture.py` | Guard: no new unused code (vulture, min confidence 60) in production sources. |
| `scripts/guards/check_yaml_lint.py` | Ratchet guard: yamllint findings in the tracked YAML may not grow. |
| `scripts/guards/dockerfile-build-check.sh` | Build-check every published Dockerfile with BuildKit's own rules, without building anything. |
| `scripts/guards/mypy-hook-negative-control.sh` | Negative control for the mypy pre-commit hook (issue #1271). |
| `scripts/guards/size_report.py` | Report file-size distribution, suggested limits and remaining split work, per group. |
| `scripts/guards/validate-deployments.sh` | Validate that every documented deployment permutation produces a compose configuration Docker will actually accept. |
| `scripts/guards/verify-embedding-models.py` | Verify that every offered embedding model actually embeds — and embeds its languages. |
| `scripts/guards/verify-install-paths.sh` | Prove the CHECKED-OUT installer can install and update every PUBLISHED release. |
| `scripts/guards/verify_vendored.py` | Verify or generate MANIFEST.json for a vendored copy of documents from this repo. |
| `scripts/guards/vulture_whitelist.py` | Names vulture must treat as used, each with the reason it stays. |

### `scripts/ops/`

| Script | What it does |
|---|---|
| `scripts/ops/download-models.py` | Download NLTK's punkt_tab parameters the engine reads, into ``$NLTK_DATA``. |
| `scripts/ops/download-models.sh` | Exit on error is removed to allow graceful error handling set -e # DO NOT use - the engine and NLTK steps report separately |
| `scripts/ops/download-password-blocklist.sh` | OpenTranscribe breached-password list installer |
| `scripts/ops/fix-model-permissions.sh` | Fix Model Cache Permissions for Non-Root User Migration |
| `scripts/ops/fix-shared-volume-perms.sh` | Repair ownership of the pipeline's shared volumes. |
| `scripts/ops/generate-ssl-cert.sh` | generate-ssl-cert.sh - Generate a local CA and a server certificate for OpenTranscribe |
| `scripts/ops/install-cosign.sh` | Install the cosign release pinned in scripts/lib/cosign.pin, verifying its SHA-256. |
| `scripts/ops/install-offline-package.sh` | OpenTranscribe Offline Installation Script Installs OpenTranscribe on air-gapped systems Usage: sudo ./install.sh |
| `scripts/ops/models-backup.py` | Back up the engine's model cache to a catalog folder, one model card per set. |
| `scripts/ops/opentr-offline.sh` | OpenTranscribe Offline Management Script Wrapper around standard OpenTranscribe operations for offline deployments Usage: ./opentr-offline.sh [command] [options] |
| `scripts/ops/speaker-profiles-backup.sh` | Speaker Profile Backup & Restore |
| `scripts/ops/uninstall-offline-package.sh` | OpenTranscribe Offline Uninstallation Script Removes OpenTranscribe from air-gapped systems Usage: sudo /opt/opentranscribe/uninstall.sh |
| `scripts/ops/voiceprint-backup.py` | Export / import / verify the OpenSearch speaker-embedding (voiceprint) indices. |

### `scripts/pipeline/`

| Script | What it does |
|---|---|
| `scripts/pipeline/cache.py` | Content keys and the PASS-only result store of the test pipeline. |
| `scripts/pipeline/cli.py` | The command line of ``scripts/pipeline/ot-pipeline`` (its usage text is in that file). |
| `scripts/pipeline/durations.py` | Measured leg walls: ``.test-matrix/pipeline/durations.json``, the median of each leg's last runs. |
| `scripts/pipeline/early.py` | Early checks of the test pipeline: the things that cost whole runs, found in under a minute. |
| `scripts/pipeline/hooks.py` | Shard the two pre-commit legs of test-matrix.sh into one pipeline leg per hook id. |
| `scripts/pipeline/impact.py` | Changed paths to ``check`` legs, from ``impact.toml``. |
| `scripts/pipeline/model.py` | The leg table of the pipeline: dataclasses, the ``legs.toml`` loader and its validator. |
| `scripts/pipeline/ot-pipeline` | One entry point for the test and release pipeline: check, prep and round, run as one DAG. |
| `scripts/pipeline/ownload.py` | The CPU load the pipeline's own legs cause, so a load gate can tell it from foreign load. |
| `scripts/pipeline/preflight.py` | Cheap checks that turn a late, expensive discovery into a red in the first two minutes. |
| `scripts/pipeline/prewarm.py` | Make the upgrade-source images local before the rehearsal's B scenarios start. |
| `scripts/pipeline/runner.py` | Run one leg as a subprocess and record what happened: its log, its verdict, the timeline rows. |
| `scripts/pipeline/scenarios.py` | The rehearsal as one leg per scenario: ``legs.toml``'s serial ``rehearse-serial`` leg, expanded. |
| `scripts/pipeline/scheduler.py` | Run the legs as a DAG under a resource pool: CPU tracks, GPU slots, singletons, a load gate. |
| `scripts/pipeline/store.py` | The scheduler's result store backed by ``cache.py``: content keys, PASS records, reuse. |

### `scripts/release/`

| Script | What it does |
|---|---|
| `scripts/release/10-preflight.sh` | Preflight — every check that can run before anything is built. |
| `scripts/release/20-bump.sh` | Bump — write the new version to every source that carries one. |
| `scripts/release/30-verify.sh` | Verify — the fast gate. |
| `scripts/release/40-build.sh` | Build the release candidate LOCALLY. |
| `scripts/release/50-scan.sh` | Scan the LOCALLY BUILT images. |
| `scripts/release/60-test.sh` | The existing pre-merge gates, run against the release candidate. |
| `scripts/release/65-rehearse.sh` | The six release scenarios: D the model downloader from a cold cache, then A fresh install, B upgrade from the previous release, C the lite (CPU-only, cloud-ASR) deployment, O the offline package with no network, and H the Helm chart on throwaway k3d clusters (CPU, then GPU). |
| `scripts/release/70-tag.sh` | Create and push the annotated release tag. |
| `scripts/release/80-publish.sh` | Push of the ALREADY-BUILT :vX.Y.Z legs and assembly of the :vX.Y.Z indexes. |
| `scripts/release/85-smoke.sh` | Install from Docker Hub and verify capability, post-publish. |
| `scripts/release/90-promote.sh` | Move :latest to the validated digest. |
| `scripts/release/95-finish.sh` | Publish the GitHub Release. |
| `scripts/release/check-version-consistency.py` | Single source of truth for "is this repo internally consistent about its version?". |
| `scripts/release/criteria-lib.sh` | The bidirectional criteria contract, in ONE place. |
| `scripts/release/demo-status-lib.sh` | The public demo's upgrade record, as the `finish` stage reads it (issue #628, criterion `demo-upgraded`). |
| `scripts/release/evidence_neutral.py` | Which changed paths can NOT invalidate a release stage's evidence. |
| `scripts/release/fresh-stack-lib.sh` | Isolated --fresh stack for release stages that need a running app (currently `test`). |
| `scripts/release/gh-account-lib.sh` | The GitHub account a release runs as. |
| `scripts/release/live-stack-lib.sh` | Shared "take the live dev stack down, put it back" logic for the stages that cannot run beside it (65-rehearse.sh, 85-smoke.sh) and for release.sh's early-exit restore. |
| `scripts/release/patch-lib.sh` | Patch/hotfix release predicates — the ONE place "is this a patch, and is its rehearsal waivable" gets decided (issue #784). |
| `scripts/release/published-repos.sh` | The set of Docker Hub repos a release MUST have published — derived, never transcribed. |
| `scripts/release/rehearse-local-source.sh` | Sourced by scripts/release/65-rehearse.sh: rehearse from the LOCAL commit, nothing pushed. |
| `scripts/release/rehearse-scenarios.sh` | Sourced by 65-rehearse.sh: the rehearsal's scenarios as named units, so a scheduler can run each on its own (`65-rehearse.sh --scenario <id>`) and one call records the verdict (`65-rehearse.sh --verdict-only`); a plain `65-rehearse.sh` runs them all in order. |
| `scripts/release/release-assets.sh` | The release-asset set `finish` must attach — SBOMs per published leg, each checksummed — derived, never transcribed. |
| `scripts/release/release-tidy.sh` | OpenTranscribe — the release closing checklist's mechanical half (issue #1370). |
| `scripts/release/release.sh` | OpenTranscribe release orchestrator. |
| `scripts/release/sign-artifacts.sh` | Sign the release file list for a tag: writes release-artifacts.sums and its signature(s), the assets the installer and `update-full` verify (docs/design/update_signing_plan.md). |
| `scripts/release/signing-keys.sh` | THE one tool for the release signing keyring (docs/design/update_signing_plan.md, developer-guide/releasing.md, "Release signing key"). |
| `scripts/release/signing-lib.sh` | Release-side signing helpers, sourced by sign-artifacts.sh and signing-keys.sh. |
| `scripts/release/test-shards.sh` | Sourced by 60-test.sh when OT_TEST_SHARDS is 2 or 4: leg 2a on several isolated --fresh stacks at once instead of one, each on its own port block (scripts/lib/port-blocks.sh, test-1..test-4) and its own GPU slot (scripts/lib/gpu-slots.sh). |
| `scripts/release/tested-legs-lib.sh` | Sourced by scripts/release/60-test.sh and 70-tag.sh: are the backend and engine images the gate ran the host-arch legs `build` recorded? |
| `scripts/release/warm_frontend.py` | Pre-compile every frontend route in a freshly started dev stack, before the browser tests. |

### `scripts/release-tests/`

| Script | What it does |
|---|---|
| `scripts/release-tests/isolated-prod-env.sh` | scripts/release-tests/isolated-prod-env.sh — run the prod+PKI check and the prod lite demo check against a GENERATED, production-grade config, never the operator's .env. |
| `scripts/release-tests/provision-test-media.sh` | Provision the small real-speech clips both release scenarios upload. |
| `scripts/release-tests/reap-abandoned-stacks.sh` | Tear down every release-test compose project whose recorded owner is no longer alive. |
| `scripts/release-tests/rehearse-preflight.sh` | Refuse a rehearsal before it starts when the host holds residue every scenario's preflight refuses. |
| `scripts/release-tests/selftest-backup-checks.sh` | Self-test for lib/backup-checks.sh: proves the encrypted-artifact check can FAIL. |
| `scripts/release-tests/selftest-cleanup.sh` | Self-test for the release harness's own cleanup logic (issue #408). |
| `scripts/release-tests/selftest-feature-checks.sh` | Self-test for lib/feature-checks.sh: proves each v0.6.0 rehearsal check can FAIL (task #14). |
| `scripts/release-tests/selftest-offline.sh` | Self-test for scripts/release-tests/test-offline-install.sh (Scenario O), with a fake docker: no daemon, no network, no image. |
| `scripts/release-tests/selftest-rollback-fault-injection.sh` | Self-test for the rollback tail's own failure detection (issue #598 §9.3). |
| `scripts/release-tests/test-cold-model-download.sh` | test-cold-model-download.sh — Scenario D: model provisioning, from an EMPTY cache, on CPU, with the images being released. |
| `scripts/release-tests/test-fresh-install.sh` | Scenario A — fresh-install via the one-liner setup script. |
| `scripts/release-tests/test-lite-mode.sh` | Scenario C — lite-mode full pipeline rehearsal (mocked cloud ASR + mocked LLM). |
| `scripts/release-tests/test-offline-install.sh` | Scenario O: install the offline package with no network and prove it runs (namespace ot-reltest-o). |
| `scripts/release-tests/test-upgrade.sh` | Scenario B — in-place upgrade from the previous published release to this one. |

### `scripts/security/`

| Script | What it does |
|---|---|
| `scripts/security/check-licenses.py` | Licence gate: classify the licence of every Python and npm package the product ships. |
| `scripts/security/check-public-headers.py` | Check the security headers, cookies and TLS posture of a deployed OpenTranscribe URL. |
| `scripts/security/dependency-audit.py` | Dependency audit gate: refuses a tree that carries a known critical/high advisory. |
| `scripts/security/dependency-diff.py` | Package-change check: what dependencies does this change add, remove or move? |
| `scripts/security/generate-sbom-report.py` | Generate a commercial-license SBOM report for backend, frontend, and base OS images. |
| `scripts/security/public-smoke.sh` | Smoke-test the anonymous surface of a deployed OpenTranscribe URL. |
| `scripts/security/push-security-reports.sh` | Push Security Reports Script Handles pre-commit hook modifications with retry logic |
| `scripts/security/security-scan.sh` | Security Scanning Script for OpenTranscribe Docker Images Uses free, open-source tools to scan for vulnerabilities and security issues No Docker Hub/Scout subscription required |
| `scripts/security/zap-baseline.sh` | OWASP ZAP baseline scan (passive: spiders for a minute, sends no attacks) of ONE URL. |

### `scripts/test/`

| Script | What it does |
|---|---|
| `scripts/test/analyze-test-timing.py` | Analyse a pytest JUnit XML and surface what is actually costing wall clock. |
| `scripts/test/dev-test-auth-config.py` | Read/write a single boolean `auth_config` row, for scripts/test/run-dev-tests.sh (issue #630). |
| `scripts/test/gate-container-python.sh` | Drop-in for backend/venv/bin/python that runs the given python argv INSIDE the gate's test image, so a gate phase written as `"$PYTEST_PY" -m pytest ...` runs on the Python, packages, ffmpeg and model caches that ship instead of on the host venv. |
| `scripts/test/gpu-scale-smoke.sh` | Smoke check for --gpu-scale dev deployments (full-test-matrix.md, Stage 2, Cycle 2B). |
| `scripts/test/lite-smoke.sh` | Smoke check for --lite / --cpu dev deployments (full-test-matrix.md, Stage 2, Cycle 2D). |
| `scripts/test/mock-asr-server.py` | A fake Gladia (cloud ASR) API v2 endpoint, for exercising cloud ASR without a vendor. |
| `scripts/test/mock-llm-server.py` | A fake OpenAI-compatible LLM, for exercising chat and the JSON-shaped LLM tasks without a model. |
| `scripts/test/mock_http.py` | Shared JSON request handler base for the mock ASR and mock LLM servers. |
| `scripts/test/model-matrix-smoke.sh` | Smoke check of the engine's model matrix on an already-running stack (pipeline leg 2e). |
| `scripts/test/mutation-verify-apply.py` | Apply one mutmut diff (read from stdin, `mutmut show <id>` format) to live source. |
| `scripts/test/rerun-failed.sh` | Re-run ONLY the failed tests of a gate run, for the fix loop. |
| `scripts/test/run-auth-e2e.sh` | Master Auth E2E Test Runner |
| `scripts/test/run-backend-tests.sh` | Run the backend suite ONCE and keep everything it produced. |
| `scripts/test/run-dev-tests.sh` | scripts/test/run-dev-tests.sh — chained local dev-cycle test runner, one command, one report. |
| `scripts/test/run-diarization-gpu-tests.sh` | The engine's ignored tests, one command: every `#[ignore]`d test of the `engine-gpu` and `engine-models` tiers (scripts/guards/tiers.toml; the list is inventory/engine.md 9b). |
| `scripts/test/run-integration-tests.sh` | OpenTranscribe — canonical local test gate (issue #21) |
| `scripts/test/run-mutation-tests.sh` | Mutation-test the security-critical modules — OPT-IN, never part of any gate. |
| `scripts/test/setup-watch-source-test-data.sh` | Seed Watch Source test data (issue #26). |
| `scripts/test/smoke-container-free.sh` | Container-free smoke check: the cheap structural checks that must stay green across moves and splits, without starting any container. |
| `scripts/test/smoke-on-built.sh` | Run one of the smoke legs (2b, 2c, 2d, 2e, speed, llm; llm-local is opt-in) of the test pipeline on its own fresh stack built from the release images: start the stack on the leg's port block, run the existing smoke against it, and always destroy the stack afterwards. |
| `scripts/test/stack-images.py` | Record the image every service of a running stack runs, and later assert a stack runs the same. |
| `scripts/test/test-all-auth.sh` | Comprehensive Authentication & Security Testing Suite Tests PKI, LDAP, OIDC (Keycloak), and FedRAMP security features |
| `scripts/test/test-fedramp.sh` | FedRAMP Compliance Testing Script Tests all authentication and security features |
| `scripts/test/test-frontend-dev-nonroot.sh` | Runtime proof for issue #1372: the dev frontend image drops root and starts Vite on a reused root-owned node_modules/.svelte-kit volume with no manual step, and on brand-new volumes too. |
| `scripts/test/test-lan-install.sh` | test-lan-install.sh - check an OpenTranscribe LAN install FROM A CLIENT DEVICE (issue #1264). |
| `scripts/test/test-ldap-auth.sh` | LDAP Authentication Testing Script for PR #119 |
| `scripts/test/test-matrix.sh` | Dispatcher for the local full-application test matrix documented in docs-site/docs/developer-guide/full-test-matrix.md. |
| `scripts/test/test-watch-e2e.sh` | Repeatable end-to-end test for Watch Sources (issue #26). |
| `scripts/test/testrun-registry.sh` | OpenTranscribe — test-run liveness registry (issue #629) |
| `scripts/test/triage-mutants.py` | Split surviving mutants into what a caller can observe and what it cannot. |

<!-- END GENERATED -->
