# backend/tests — the whole test tree (api, unit, e2e, integration, redaction, transcription)

## ⚠️ A NOT MEASURED phase is not a pass, and the gate's exit code says so

A phase that declines to be counted prints `NOT MEASURED`; `run-integration-tests.sh` exits 4 (`run-dev-tests.sh` exits 5, `60-test.sh` records `not-measured`). Exit codes, the `RUN_*` read-by-a-test rule (there is no `GATED_FILES` list) and the measurements: `backend/tests/notes/gate-exit-codes.md`.

## Purpose

`./scripts/test/run-integration-tests.sh` is **THE pre-merge gate**: unit/API suite, the security suites under `FIPS_MODE=true` (one pass; no FIPS-off phase, no `RUN_*`-gated phase), `-m integration`, `-m gpu`, model-vs-schema drift. It needs the live stack (`./opentr.sh start dev`). **Every pytest phase runs INSIDE the stack's backend image** (the `gate` target of `Dockerfile.test`, via `scripts/test/gate-container-python.sh`: `--network host`, same-path mounts, GPU only on GPU phases, never GPU 0), so the gate exercises the Python, packages and ffmpeg that ship. `--host-venv` runs on `backend/venv` instead: a quick loop, not evidence. Wiring: `scripts/notes/dev-test-gate.md`; guard `unit/tooling/test_gate_container_runtime.py`.

GitHub Actions `backend-tests` is a safety net only: fresh Postgres, `backend/requirements.txt` plus `backend/requirements-test.txt` (**never `requirements-dev` in CI**), `SKIP_S3`/`SKIP_OPENSEARCH` forced `True`. CI shards the suite (`--splits 8`, issue #1099; refresh recipe in `docs-site/docs/developer-guide/testing.md`; pinned by `test_ci_sharding.py`). E2E is local-only: `./scripts/test/e2e/run-e2e.sh` and `run-e2e-smoke.sh`. Per-suite prose: `README.md`, `AUTH_TEST_SETUP.md`, `e2e/README.md`.

## ⚠️ A branch that adds a migration must be tested against a stack that has APPLIED it

`conftest` defaults `POSTGRES_PORT` to **5176, the dev stack**, which runs whatever the *main* repo has checked out. A worktree whose branch adds a migration therefore tests its code against master's schema; once that produced 13 failures that read as real breakage (`relation "file_facts" does not exist`) and were reported as pre-existing. `tests/fixtures/stack_preflight.py` now refuses it (exit 3; override `ST_ALLOW='schema-head=<reason>'`; `scripts/notes/stack-target.md`). Use an isolated `--fresh` stack: `POSTGRES_PORT=5276 OPENSEARCH_PORT=5280 pytest tests/...`. Before believing a schema failure, check `SELECT version_num FROM alembic_version;` in the stack's Postgres. A green from the wrong schema is worse than a red.

## Key files

- `conftest.py` sets env **before** `app.*` imports and imports `app.main`/`User` **lazily inside `client` and the user fixtures** (a process requesting none never pays the ~12 s app import). Module-level repo scans in test files must be `functools.cache`d and called from the test body (`unit/tooling/test_no_repo_scan_at_import.py`). A whole-tree sweep is wrapped in `tests/fixtures/repo_scan.cached_scan` (keyed on `git ls-files -s` plus dirty-file content, shared by xdist workers; `OT_SCAN_CACHE=off` recomputes; pinned by `unit/tooling/test_repo_scan_cache.py`). `db_session` = savepoint isolation surviving `commit()`; `client` overrides `get_db`; an autouse fixture patches `Task.apply_async` so `.delay()` never reaches a broker.
- `e2e/conftest.py` and `e2e/pytest.ini` (its own marker set): `e2e/CLAUDE.md`.
- Golden fixtures: `fixtures/boundary/karpathy_10m.{rawinfer,ref.words,baseline}.json` (frozen GPU output replayed through the CPU smoother: WSER/island/DER drift gate) and `fixtures/redaction/{segments,expected_label_style}.json`.
- Fixture plugins, conftest visibility, `tests.run_identity`: `fixtures/CLAUDE.md`.

## Markers and gates (detail: `backend/tests/notes/markers-and-gates.md`)

- ⚠️ **A test that cannot run here is DESELECTED by marker, never left to skip.** Skips count toward `run-integration-tests.sh`'s ceiling (now **0**); past it the phase reports NOT MEASURED and buries the skips that mean something. Never raise the ceiling to make room. Markers for this: `multi_gpu` (needs `--gpu-scale` topology, selected back in when up), `opt_in_gate` (own `RUN_*` variable), `host_venv_only` (package the gate image lacks; skip inside the test, never module-level `pytest.importorskip`).
- A new integration module is serial by default; list it in `tests/integration/self_contained.txt` (the gate's `INTEGRATION_SELF_CONTAINED`) only if it touches no live service (`test_integration_split_is_a_partition.py`, `test_self_contained_integration_modules_touch_no_live_stack.py`).
- The gate resolves Redis host/port/password per phase; unit and FIPS phases UNSET them. A bare `pytest tests/integration` outside the gate needs the three `REDIS_*` variables set yourself.
- Registered markers live in `pyproject` and `--strict-markers` makes an unregistered one a collection error: register new ones. The e2e markers live in `e2e/pytest.ini`.
- **No module-level `import torch` under `tests/unit` or `tests/api`**: import inside the test or fixture (`test_no_module_level_torch_import.py`).
- **CUDA guard (#719):** unless `-m` can select `gpu`, `conftest.py` sets `CUDA_VISIBLE_DEVICES=-1`; a `gpu` test under the guard ERRORS, never skips. Escape hatch `OT_TEST_CUDA_VISIBLE_DEVICES`. **CUDA order is not nvidia-smi order here**: `CUDA_VISIBLE_DEVICES=1` without `CUDA_DEVICE_ORDER=PCI_BUS_ID` is the A6000 (incident 2026-12-05); every script that sets it must set the order too (`unit/tooling/test_cuda_device_order_guard.py`).
- ⚠️ The seven security-suite `RUN_*` gates are GONE (all those files run by default) though their header comments still name them. **Grep `gate_enabled("<VAR>")`, never the bare name** (`unit/tooling/test_gate_run_env_vars_are_live.py`). Live gates: `RUN_SEARCH_QUALITY_TESTS`, `RUN_SCHEMA_DRIFT_TESTS`, `RUN_AUTH_E2E`, `RUN_PKI_E2E`, `RUN_INDEX_AUDIT`.
- **MinIO/OpenSearch tests auto-enable by TCP probe** of `localhost:5178`/`5180`. Stack down means those suites **skip silently**: a green local run proves less than it looks.

## Test-quality gate (detail: `backend/tests/notes/audit-tests-gate.md`)

`scripts/guards/audit-tests.py` runs on every commit and in CI; `tests/e2e` is scanned too. It rejects `!=` status assertions (passes on a 500), assertions only inside `if status == 200`, assertions only inside a loop over a runtime iterable, `assert` on an `or` chain, only-`assert_called_once_with` tests, and `except: pass` in a test body. Allowlist entries are `<file>::<test>::<category>  # reason`; a stale entry fails the run. Never widen an assertion to clear a finding. Run `python3 scripts/guards/audit-tests.py --selftest` after touching a detector, with a must-fire and a must-stay-clean fixture.

## Plan tests, statement budgets, access matrix (detail: `backend/tests/notes/plan-tests-and-access-matrix.md`)

- Query-plan tests import `app_plan` (never `tests.app_plan`) and assert by name (`assert_index_used`, `assert_no_seq_scan`), never on costs; statement counts use `query_budget.count_at_two_sizes`. Thousands of rows: declare `PLAN_SEED = Seed(...)` via `tests.fixtures.seed_cache`.
- `unit/auth/test_platform_access_matrix.py` fails on a new platform route until `scripts/build/generate-platform-access-matrix.py --write` regenerates `docs/security/platform-access-matrix.tsv` and its diff is read. Hand-written tables in `fixtures/platform_access_matrix_tables.py` show `UNCLASSIFIED` for new items.

## ⚠️ Gate tests may not depend on dev DATA or a fixed wall-clock budget

Seed what you assert on; no fixed time budgets. Failure history and rules: `backend/tests/notes/gate-tests-and-dev-data.md`.

## Safety and cleanup (issue #1195)

E2E and integration tests must never persist changes to dev data (`unit/tooling/test_e2e_data_hygiene.py`); leftovers are swept by `./opentr.sh test-cleanup`. Rules and stack preflight (rule out the STACK before calling a test flaky): `backend/tests/e2e/CLAUDE.md`.

## Gotchas (detail: `backend/tests/notes/integration-test-gotchas.md`)

- Many endpoints `db.close()` the request session: capture ids first or `db_session.get(Model, id, populate_existing=True)`.
- Patch a name where it is looked up (`unit/tooling/test_patch_targets_reach_their_lookup.py`); the shared fake Redis must answer every command the app sends (`unit/tooling/test_fake_redis_covers_app_calls.py`).
- `tests/integration/` is a directory, not a marker: `integration`, `gpu` and a few service-free tests live there.
- `integration/test_deletion_residue_live.py` is the "does delete really delete" gate; `live` mode measures the code the backend at that URL serves, not your branch. `test_orphan_sweep_storage.py` uses a THROWAWAY bucket, never the media bucket.
- Diarization GPU tests are the engine's own (cargo): `./scripts/test/run-diarization-gpu-tests.sh [--gpu N] [--smoke] [--parity ...]`; never GPU 0.
- `db_session` rolls back the DB, **not MinIO or OpenSearch**.
- `--dist loadgroup`: tests sharing mutable global state need `pytest.mark.xdist_group("<name>")` or they deadlock on `system_settings_key_key`.
- A DDL test takes `ddl_session` (template-database clone) and no marker; only DDL on the shared database keeps `ddl_exclusive` on the TEST (`notes/ddl-isolation-lock.md`).
- E2E runs from the repo root, so `e2e/pytest.ini` is the rootdir config and the pyproject `addopts` do **not** apply.

## Other suites and tools

- Mutation testing is opt-in, never in the gate or CI: `./scripts/test/run-mutation-tests.sh --module <name>`; a surviving mutant is a finding, never loosen a test (`backend/tests/notes/mutation-testing.md`).
- DB-backed tests without the dev stack, DB test tiers, heaviest-first order: `backend/tests/notes/db-tests-without-stack.md`.
- Dev-loop speed aids (never evidence; refused in a gate): `backend/tests/notes/dev-loop-speed.md`.
- RAG evaluation harness: `backend/tests/eval/CLAUDE.md`. Chat suites, mock LLM (`--with-mock-llm`), mock cloud ASR (`--with-mock-asr`), document export fixtures: `backend/tests/fixtures/CLAUDE.md`.
