# backend/tests/e2e — E2E safety rules and cleanup

Playwright + pytest browser suite; local-only. Fixtures, markers and `RUN_*` gates: `backend/tests/CLAUDE.md`. Own marker set and rootdir config: `pytest.ini` (the pyproject `addopts` do not apply).

```bash
./scripts/test/e2e/run-e2e.sh                         # full suite, headless
./scripts/test/e2e/run-e2e-smoke.sh                   # quick subset
./scripts/test/e2e/run-e2e.sh -m upload               # by marker
DISPLAY=:11 pytest backend/tests/e2e/ -v --headed     # visible on XRDP
```

Needs the dev stack (`./opentr.sh start dev`). Test creds `admin@example.com` / `password`.

## Safety rules (non-negotiable; enforced by `unit/tooling/test_e2e_data_hygiene.py`; full text: `backend/tests/e2e/notes/safety-rules.md`)

- **E2E must never persist changes to dev data.** Upload tests delete what they create; transcript-edit tests use the cancel path only. Cleanup goes in a `finally`, a deleting fixture teardown or `addfinalizer`: a delete on the happy path does not count, and `page.close()` teardown is not data cleanup.
- **Never name a persistent object with a fixed identity.** Emails, names and titles carry a `uuid4`/random suffix. Add your prefix to `ORPHAN_PATTERNS` in `scripts/dev/cleanup-test-users.py` (users) or `scripts/dev/cleanup-test-data.py` (everything else; `unit/tooling/test_cleanup_test_data_safety.py` fails on an unregistered prefix) in the same commit. Chat titles use `unique_conversation_title()` from `conftest.py`.
- **Negative-login tests use a nonexistent account** (`nonexistent@example.com`, `nosuchuser-e2e@example.com`), never a wrong password for `admin@example.com`: lockout is per resolved account and escalates, poisoning every later login. Registration forms are exempt.
- **A test that runs real infrastructure tooling must be scoped to a namespace no real object can occupy, and the scoping must be asserted** (issue #693): an unscoped straggler-cleanup test destroyed 17 containers of the live dev stack from a plain `pytest tests/` (`unit/tooling/test_opentr_stop_container_scoping.py`).
- Dev relaxes auth limits (`deploy/compose/dev/docker-compose.dev.yml`); prod never loads that overlay, so do not write a test that only passes under the relaxed values, and do not add a session-cap e2e test (unit/API level only). `shared_auth_state`/`gallery_page` log in once per session for this reason.
- Frontend auth is httpOnly-cookie based: in-page API calls use `fetch(..., {credentials: 'same-origin'})`. `GET /api/auth/session` is the session probe (200 for anonymous, never 401).

## Cleaning up after tests (issue #1195; full text: `backend/tests/e2e/notes/cleanup-after-tests.md`)

**A test leaves nothing behind**, on success, failure or a killed worker, in anything outside the `db_session` savepoint (OpenSearch, MinIO, Postgres databases, docker resources, Redis keys, tmp trees). Three layers:

1. Teardown on every failure path: a creation sits in a `try` whose `finally` removes it, or immediately before that `try` (`unit/tooling/test_test_artifact_teardown_discipline.py`).
2. A registered shape for everything a killed run can leave (`unit/tooling/test_test_artifact_sweep.py`, `scripts/lib/test_artifact_sweep.py`); docker resources carry `--label ot-test-artifact=1`; use a lowercase prefix plus `uuid4().hex[:N]`.
3. Liveness: each pytest controller registers a flock marker in the main checkout's testruns directory (`tests/fixtures/testrun_marker.py`) so a concurrent sweep never removes a store in use.

Also: corpus-injected files tear down through `purge_injected`; an IdP overlay is started by the stack, never by a test (`idp_overlay.py`); a docker build in a test labels its image and removes it by label, never a prune; test a bash cleanup trap by running the real script with stubs. The sweep is `scripts/dev/cleanup-test-data.py` (dry run by default) or `./opentr.sh test-cleanup --fresh <name> [--dry-run]`; against an isolated stack export every `*_PORT`.

## ⚠️ Before debugging a "flaky" test, rule out the STACK (issue #431; `backend/tests/e2e/notes/stack-preflight.md`)

A flapping backend (the SPA renders only after `GET /auth/session`, behind a 60 s timeout) or a split Vite module graph mimics order-dependent flakiness; the session preflight (`session_guards.py`, cases in `test_preflight_guard.py`) catches both. **Running `pre-commit` while E2E runs manufactures E2E failures.** An absence-asserting sibling test cannot catch a broken store, because breakage produces absence too. Host interface churn (compose projects starting or stopping) makes Chromium cancel a load with `net::ERR_NETWORK_CHANGED` (D-043); Chromium has no switch to disable that, so `navigation_retry.py` retries `page.goto`/`page.reload` once for exactly that error and raises every other failure at once. A load that finishes but whose start-up modules were cancelled is the app's to recover: `frontend/static/boot-recovery.js` reloads once (D-069).

## Evidence and special phases

- Failure traces: `pytest.ini` adds `--tracing retain-on-failure --screenshot only-on-failure` into the gitignored `test-results` directory; `trace_capture.py` wraps `browser.new_context` so custom contexts are traced too (`playwright show-trace <zip>`). Do not launch your own browser in a test. `OT_VITE_DEBUG='vite:*'` adds Vite's log; `test_dev_server_ssr_smoke.py` separates a dead dev server from a broken test.
- Visual phase: `visual_corpus` tests (gallery, file detail, speakers, search) are deselected in `run-e2e.sh` and measured by `./scripts/test/e2e/update-visual-baselines.sh --check` (exits 5 on any change). Run it before a release or after a UI change.
- Playback format matrix (`test_media_playback.py::TestFormatMatrix`, pending wave run): needs a wide-encoder ffmpeg (`/opt/ffmpeg-9.1` or `PLAYBACK_FFMPEG_DIR=<dir>`), not the backend image's minimal one. Run with `--browser chromium --browser firefox`.
