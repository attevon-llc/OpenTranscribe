---
title: Testing
description: The test bar, how to run the backend, end-to-end and dev-cycle suites, the overlays and opt-in phases of run-dev-tests.sh, and how to write tests.
---

OpenTranscribe tests at three levels: unit and API tests, integration tests that need a live service, and end-to-end
browser tests. Fixtures and CI are on [Test fixtures and harness notes](./testing-fixtures.md) and
[Test CI](./testing-ci.md).

## The bar, and where it does not apply

**Production code ships with tests that would actually fail if the code were wrong.** Not tests
that execute the code, tests that *notice*. The difference is the subject of
[Test quality](./test-quality.md#test-quality-a-test-that-cannot-fail-is-worse-than-no-test).

1. **Watch the test fail before the fix.** A test you have never seen red is not evidence. When a fix is already in
   place, break it deliberately, confirm the test goes red, and restore.
2. **Assert the outcome, not the absence of an exception.** Assert characters extracted, rows written, the exact
   status code: something a broken implementation could not produce.
3. **Never loosen a test to make it pass, and never allowlist a finding you could fix.** See "Fix the finding, never
   silence it" in the repository's `CLAUDE.md`.

:::tip[Quick prototypes and spikes are explicitly exempt]
Throwaway code exploring whether an approach works does not need a test harness. The bar scales with the project:
a spike answers a question and is deleted or rewritten; production code is depended upon.
:::

## Test structure

```text
backend/tests/
├── conftest.py     # shared fixtures
├── api/            # API tests (api/endpoints/ per router)
├── unit/<domain>/  # unit tests, one folder per domain (auth, files, search, tooling, ...)
├── integration/    # tests that need a live service
├── e2e/            # Playwright browser tests, with their own conftest.py
├── fixtures/       # shared helpers and media (see testing-fixtures)
└── eval/ parity/ pki_auth/ redaction/ services/ transcription/
```

`backend/tests/CLAUDE.md` lists the markers and gates; `backend/tests/e2e/CLAUDE.md` the e2e fixtures.

## Running tests

Use the backend virtual environment (never the host Python): `cd backend && python3 -m venv venv && venv/bin/pip install -r requirements-dev.txt`,
then `venv/bin/playwright install chromium`.

```bash
backend/venv/bin/pytest backend/tests/ --ignore=backend/tests/e2e/ -v        # unit and API
backend/venv/bin/pytest backend/tests/api/test_auth_config_service.py -v     # one file
./scripts/test/run-backend-tests.sh --throwaway-db <pytest args>              # worktree without the dev stack
./scripts/test/e2e/run-e2e.sh        # full e2e, headless; run-e2e-smoke.sh for the quick subset
DISPLAY=:11 backend/venv/bin/pytest backend/tests/e2e/test_login.py::TestLoginSuccess -v --headed
```

E2E needs the dev stack (`./opentr.sh start dev`). `run-e2e-first-run.sh` and
`update-visual-baselines.sh` are described in `scripts/test/e2e/CLAUDE.md`. Visual baselines:
[Visual regression baselines](./visual-baselines.md).

`run-backend-tests.sh` writes its log, JUnit XML and metadata to `$OT_TEST_OUT_DIR/<checkout-hash>/` (default
`/tmp/ot-backend-tests/<checkout-hash>/`), so runs from different checkouts never overwrite each other; `--summary`,
`--failures` and `--log` describe the last run of the checkout you are in. The newest 10 runs are kept
(`OT_TEST_KEEP_RUNS`).

### The one-command dev-cycle check

`scripts/test/run-dev-tests.sh` chains the backend gate, the e2e suite and the frontend check into one report. It is
not [`scripts/test/test-matrix.sh`](./full-test-matrix.md), the exhaustive deployment rehearsal run before a release.

```bash
./opentr.sh start dev                            # the live stack must be up first
./scripts/test/run-dev-tests.sh --full           # backend gate + full e2e + frontend check
./scripts/test/run-dev-tests.sh --fast           # backend gate (e2e smoke subset) + frontend check
./scripts/test/run-dev-tests.sh --backend-only   # just scripts/test/run-integration-tests.sh
./scripts/test/run-dev-tests.sh --e2e-only       # just the full e2e suite
./scripts/test/run-dev-tests.sh --frontend-only  # just the frontend check, no stack needed
```

Mode flags compose. Backend-gate flags pass through (`--e2e-smoke`, `--search-quality`, `--no-coverage`); run the
script with no arguments for the full list. Per-phase logs go to a fresh `/tmp/ot-run-dev-tests.*` directory printed in
the final report. Exit codes: `0` pass, `1` gate failed, `2` misuse, `3` precondition unmet (for example the stack is
not up), `5` NOT MEASURED (a phase verified nothing). It is `5` because `4` means operator abort in the release
contract.

#### Overlay auto-orchestration

The phases need auth and LLM test containers; the script starts and stops them for you. `--mock-llm`,
`--with-keycloak-test` and `--with-ldap-test` come up when tests that need them are in scope; each overlay this run
started is torn down on exit and any `auth_config` setting it flipped is restored. An overlay already running is left
alone.

```bash
./scripts/test/run-dev-tests.sh --all-overlays    # also --with-watch and --with-mock-asr
./scripts/test/run-dev-tests.sh --with-gpu-scale  # multi-GPU topology; skips on a single-GPU host
./scripts/test/run-dev-tests.sh --no-overlays     # the stack is already configured; skip detection
./scripts/test/run-dev-tests.sh --list-overlays   # print the resolved set, start nothing
./scripts/test/run-dev-tests.sh --dry-run         # also print the exact opentr.sh command
```

`scripts/lib/dev-test-overlays.sh` is the source of truth for what is managed; a `--with-*` flag missing from it is
either out of scope with a reason (`--with-pki` needs the prod/nginx overlay) or fails
`test_run_dev_tests_overlay_coverage.py`.

#### Strict opt-in phases

These are never part of `--full` or `--fast`; each is also a complete invocation on its own.

```bash
./scripts/test/run-dev-tests.sh --with-gpu-diarization  # the engine's real-GPU diarization tests; cargo builds, needs an idle GPU
./scripts/test/run-dev-tests.sh --with-mutation-tests   # one module (default spans); MUTATION_TEST_MODULE=<module>
./scripts/test/run-dev-tests.sh --with-pipeline-smoke   # upload -> ASR and diarization -> search -> a real local LLM chat answer
./scripts/test/run-dev-tests.sh --with-summary-eval     # wiring check of the summary quality harness, no verdict
```

Run `scripts/test/run-mutation-tests.sh --all` by hand for a full mutation run (hours). All four need the live stack's
`.env`. GPU diarization also needs the models (`./opentr.sh engine models pull --set diar`); without them it exits 3.
Target a GPU with `ENGINE_GPU_DEVICE_ID=<index>` (never 0 on the shared host).

**`--with-pipeline-smoke` is the only test that proves the pipeline works end to end.** Other e2e tests check that an
upload lands or drive the UI against a file already `completed`. This one uploads
`backend/tests/fixtures/media/sample_short.wav` (10 s of real speech), waits for the real pipeline, searches for a word
from the actual transcript, then asks a real local model a question through the chat UI. It starts `--with-llm-test`
if needed (a GPU-backed vLLM on `LLM_TEST_GPU_DEVICE_ID`, minutes cold) and stops it if this run started it. The stack
is started at most once per run, with the union of the flags needed, using `up --wait`. The test pipeline's
`llm-real` leg runs the same test against Anthropic instead, on one engine card and no vLLM
(`PIPELINE_SMOKE_LLM=anthropic`). The model is registered through the stack's own LLM settings, and the key is
`ANTHROPIC_API_KEY` from the main checkout's `.env`, read by name when the leg runs and handed to that one process
through its environment: never an argument, never the stack start, and any output that carries it is masked. With
no key the leg is NOT MEASURED (exit 4) and says why; it never skips or passes. Anthropic is a remote provider, so
the chat masking rules apply; the leg stays on the committed clip. `smoke-on-built.sh llm-local` and
`--with-pipeline-smoke` keep the local vLLM (a second card; not part of `prep` or `round`).

## Writing tests

```python
def test_login_success(client, normal_user):
    response = client.post("/api/auth/token", data={"username": normal_user.email, "password": "password123"})
    assert response.status_code == 200
    assert "access_token" in response.json()
```

```python
class TestMyFeature:
    def test_feature_works(self, authenticated_page: Page):
        authenticated_page.click("#feature-button")
        expect(authenticated_page.locator("#result")).to_be_visible()
```

| Unit fixture | Provides |
|---|---|
| `db_session` | database session with transaction rollback |
| `client` | FastAPI TestClient |
| `normal_user`, `admin_user` | created users |
| `user_token_headers`, `admin_token_headers` | auth headers |

| E2E fixture | Provides |
|---|---|
| `page`, `login_page`, `authenticated_page` | fresh page, page at login, page logged in as admin |
| `auth_helper`, `api_helper` | login, logout, register; backend API calls |
| `console_errors` | captured browser console errors (assert none) |
| `base_url`, `backend_url` | frontend and backend URLs |

E2E suites never persist changes to dev data; negative login tests use a nonexistent account. Debugging: `--headed`
to watch, `--video retain-on-failure`, `--screenshot only-on-failure`, `page.wait_for_timeout(5000)` to pause, and the
`console_errors` fixture for browser errors.
