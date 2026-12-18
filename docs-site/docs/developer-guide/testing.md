---
---

# Testing

OpenTranscribe has comprehensive testing at multiple levels: unit tests, integration tests, and end-to-end browser tests.

## The bar, and where it does not apply

**Production code ships with tests that would actually fail if the code were wrong.** Not tests
that execute the code — tests that *notice*. The difference is the subject of
[Test quality](#test-quality-a-test-that-cannot-fail-is-worse-than-no-test) below, and it is not
theoretical: a suite can carry an assertion that passes against an empty index or a marker that
selects nothing.

Three rules follow from that:

1. **Watch the test fail before the fix.** A test you have never seen red is not evidence that it
   is checking anything. When a fix is already in place, break it deliberately, confirm the test
   goes red, and restore.
2. **Assert the outcome, not the absence of an exception.** `n/N succeeded` is not a measurement
   if a success can be empty. Assert *characters extracted*, *rows written*, *the exact status
   code* — something a broken implementation could not produce.
3. **Never loosen a test to make it pass, and never allowlist a finding you could fix.** If the
   test is wrong, fix it for the stated reason. If the product is wrong, fix the product. See
   the "Fix the finding, never silence it" rule in the repository's `CLAUDE.md`.

:::tip[Quick prototypes and spikes are explicitly exempt]
Throwaway code exploring whether an approach works does **not** need a test harness, and imposing
one is a good way to make exploration expensive. The bar scales with the project: a spike answers
a question and is deleted or rewritten; production code is depended upon. If it is genuinely
ambiguous which mode a change is in, ask — do not guess in either direction.
:::

## Test Structure

```text
backend/tests/
├── conftest.py              # Shared fixtures for unit/integration tests
├── api/                     # API tests (api/endpoints/ for per-router tests)
├── unit/                    # Unit tests
├── integration/             # Tests that need a live service
├── e2e/                     # End-to-end browser tests
│   └── conftest.py          # E2E fixtures (many suites live beside it; `ls backend/tests/e2e`)
└── test_*.py                # Other top-level tests
```

## Running Tests

### The one-command dev-cycle check

`scripts/test/run-dev-tests.sh` chains the backend gate, the full E2E suite, and the frontend check
into one command with a single consolidated pass/fail report — the fast "does my current branch
work" loop for ordinary development. It is **not** the same tool as
[`scripts/test/test-matrix.sh`](full-test-matrix.md), which is the exhaustive deployment-mode
rehearsal (dev/prod/lite/PKI/GPU-scale/fresh-install/upgrade) run before cutting a release, not
during ordinary development.

```bash
./opentr.sh start dev                     # live stack must be up first

./scripts/test/run-dev-tests.sh --full         # backend gate + full e2e + frontend check
./scripts/test/run-dev-tests.sh --fast         # backend gate (e2e smoke subset) + frontend check
./scripts/test/run-dev-tests.sh --backend-only # just the scripts/test/run-integration-tests.sh gate
./scripts/test/run-dev-tests.sh --e2e-only     # just the full e2e suite
./scripts/test/run-dev-tests.sh --frontend-only # just the frontend check, no live stack needed
```

Mode flags are composable — pass more than one to union their phases (e.g.
`--backend-only --frontend-only`). Extra backend-gate flags the release `test` stage and the
test matrix use are passed straight through: `--e2e-smoke`,
`--search-quality` and `--no-coverage` (see `./scripts/test/run-dev-tests.sh` with no arguments
for what each does).

`--full` runs the entire e2e suite instead of the smoke subset. Read the per-phase report the
script prints for timings; they depend on the host.

#### Overlay auto-orchestration

The backend/e2e phases need certain auth/LLM test containers up — `run-dev-tests.sh` starts and
stops them for you, the same way it already did for the mock-LLM overlay alone before this was
generalized:

```bash
./scripts/test/run-dev-tests.sh --all-overlays    # also bring up --with-watch / --with-mock-asr
./scripts/test/run-dev-tests.sh --overlay-only    # ONLY the overlay_gated tests, with their overlays up
./scripts/test/run-dev-tests.sh --with-gpu-scale  # exercise the multi-GPU worker topology;
                                              # auto-skips with a clear message on a
                                              # single-GPU deployment — never auto-started
                                              # under any other flag
./scripts/test/run-dev-tests.sh --no-overlays     # escape hatch: stack is already configured
                                              # as desired, skip all overlay auto-detection
./scripts/test/run-dev-tests.sh --list-overlays   # print the resolved overlay set, start nothing
./scripts/test/run-dev-tests.sh --dry-run         # + the exact opentr.sh command, start nothing
```

Which overlays get resolved depends on the requested phase — `--mock-llm`, `--with-keycloak-test`,
and `--with-ldap-test` come up automatically when the tests that need them are in scope. Each
overlay this run started is torn back down on exit, and any `auth_config` DB setting it flipped
(`oidc_enabled`/`ldap_enabled`) is restored to its prior value — an overlay already running before
this script started is left alone (not this run's to stop). `scripts/lib/dev-test-overlays.sh`'s
overlay table is the source of truth for exactly what's managed; every other `opentr.sh --with-*`
flag not in that table is either intentionally out of scope (documented inline with a reason —
e.g. `--with-pki` needs the prod/nginx overlay, not the dev stack this script targets) or a gap a
unit test (`test_run_dev_tests_overlay_coverage.py`) will fail the build over.

#### Strict opt-in phases

Three more flags, **never** included by `--full`/`--fast` — each is also a valid phase selector
on its own (a bare `--with-mutation-tests` is a complete invocation):

```bash
./scripts/test/run-dev-tests.sh --with-gpu-diarization   # the engine's real-GPU diarization
                                                     # tests (run-diarization-gpu-tests.sh);
                                                     # cargo builds, several minutes, needs an
                                                     # idle GPU
./scripts/test/run-dev-tests.sh --with-mutation-tests    # a single-module mutation-testing run
                                                     # (default module: spans, ~1-3 min);
                                                     # override with MUTATION_TEST_MODULE=<module>
./scripts/test/run-dev-tests.sh --with-pipeline-smoke    # the ONLY test that pushes a fixture through
                                                     # real upload -> ASR/diarization -> search ->
                                                     # a real local LLM chat answer, start to
                                                     # finish (tests/e2e/test_full_pipeline_smoke.py)
./scripts/test/run-dev-tests.sh --with-summary-eval      # a wiring check of the summary quality
                                                     # harness: one tail-meeting summary per arm
                                                     # against the same local LLM; no verdict
                                                     # (the gate is scripts/bench/run-summary-eval.sh)
```

Never `--all` (hours) through `--with-mutation-tests` — run `scripts/test/run-mutation-tests.sh --all`
by hand for that. All three need the live stack's `.env`, and GPU diarization additionally needs
the speakrs models provisioned under `MODEL_CACHE_DIR` (`./opentr.sh engine models pull --set diar`);
without them the wrapped script exits 3 (nothing measured) rather than passing. To target a specific
GPU (never 0), set `ENGINE_GPU_DEVICE_ID`, for example
`ENGINE_GPU_DEVICE_ID=<index> ./scripts/test/run-dev-tests.sh --with-gpu-diarization`.

**`--with-pipeline-smoke` exists because nothing else in the suite proves the pipeline actually
works end to end.** Every other e2e test either checks an upload merely *lands* in the backend
(`test_upload.py`, 30s poll on the file record, never on completion) or drives the UI against a
file that was *already* `status == "completed"` from an earlier session
(`test_file_detail_transcript.py`, `test_search.py`). This is the one test that uploads
`backend/tests/fixtures/media/sample_short.wav` (10s of real speech — not the silent
`e2e/fixtures/sample_audio.wav` sine tone, which produces zero ASR segments), waits for the real
pipeline to finish, pulls a word out of the *actual* transcript and confirms search finds it, then
asks a real local model (not the deterministic `--with-mock-llm`) a real question about the file
through the real chat UI. It brings up `--with-llm-test` itself if not already running (a real
GPU-backed vLLM on `LLM_TEST_GPU_DEVICE_ID`; it takes several minutes cold) and stops it again on exit if this run was the one that started it.
`run-dev-tests.sh` starts the stack at most once per run, with the union of the flags it needs (the
phase overlays, `--gpu-scale`, `--with-llm-test`); that start is `up --wait`, so it returns when vLLM's
healthcheck passes.

Per-phase logs are written to a fresh `/tmp/ot-run-dev-tests.*` directory and the path is
printed in the final report. Exit codes follow `scripts/release/release.sh`'s convention: `0` pass, `1`
gate failed, `2` misuse, `3` precondition unmet (e.g. the dev stack isn't up) — plus `5` for
NOT MEASURED (a phase verified nothing). It is `5`, not `4`, because `4` already means operator
abort in the release contract.

### Backend test run artifacts

`./scripts/test/run-backend-tests.sh` writes its log, JUnit XML and metadata to
`$OT_TEST_OUT_DIR/<checkout-hash>/` (default `/tmp/ot-backend-tests/<checkout-hash>/`), where the hash
identifies the checkout, so runs from different checkouts never overwrite each other, and
`--summary`, `--failures` and `--log` describe only the last run of the checkout you are in.
The newest 10 runs per checkout are kept (`OT_TEST_KEEP_RUNS`).

### Summary evaluation concurrency

`scripts/bench/run-summary-eval.sh --concurrency N` (also `benchmark_summary.py run --concurrency N`) runs
up to N summaries at once. The default is 1, strictly sequential, so new runs stay comparable with
old ones. The test vLLM accepts 16 sequences (`--max-num-seqs`) and each summary holds up to 4 slice
calls, so 3 to 4 is the useful range there; higher only queues (see
[Performance Tuning](../operations/performance-tuning.md#llm-throughput)).

- Only cells of the same arm and run block overlap. The harness patches the arm's rule text into the
  app module, so two arms are never in flight together, and each block keeps its seeded arm order.
- Records are appended as each cell finishes, so within an arm their order in `records.jsonl` is
  completion order. `--resume` and `--retry-errors` behave exactly as before.
- `meta.json` and `runinfo.json` record `concurrency`. Per-cell `wall_s` and call `latency_s` are
  **not comparable** with a sequential run when it is above 1 (`runinfo.json` sets
  `latency_comparable: false`); `seconds_per_summary` is wall clock over cells, so it is the figure
  that stays meaningful.
- `replay-merge` honours the same `--concurrency` (`run-summary-eval.sh` passes it through). All
  `old`-rule merges run together, then all `new`-rule merges, for the same reason: the rule text is a
  patched module global. Each finished row is appended to `replay.jsonl` immediately and a rerun
  skips rows already there, so an interrupted replay keeps its work; `replay_summary.json` is
  computed from that file at the end.

### Prerequisites

Use the backend virtual environment, installing the pinned test dependencies into it (never into
the host Python):

```bash
cd backend && python3 -m venv venv   # once; see the repository CLAUDE.md for the full install
source venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium
```

### Unit Tests

Unit tests run against the backend without requiring the full dev environment:

```bash
# Run all unit tests
pytest backend/tests/ --ignore=backend/tests/e2e/ -v

# Run specific test file
pytest backend/tests/api/test_auth_config_service.py -v

# Run with coverage
pytest backend/tests/ --ignore=backend/tests/e2e/ --cov=app -v
```

### E2E Tests

End-to-end tests require the dev environment running:

```bash
# Start dev environment
./opentr.sh start dev

# Run all E2E tests (headless) through the wrapper — the supported entry point
./scripts/test/e2e/run-e2e.sh              # quick subset: ./scripts/test/e2e/run-e2e-smoke.sh

# Or call pytest directly
pytest backend/tests/e2e/ -v

# Run with a visible browser (needs a desktop display; set DISPLAY accordingly)
pytest backend/tests/e2e/ -v --headed

# Run specific test
pytest backend/tests/e2e/test_login.py::TestLoginSuccess -v
```

## E2E Test Categories

### Login Tests

| Test Class | Description |
|------------|-------------|
| `TestLoginFormValidation` | Required field validation |
| `TestLoginSuccess` | Successful login scenarios |
| `TestLoginFailure` | Failed login scenarios |
| `TestLoginSecurity` | Password hiding, rate limiting |
| `TestLoginSession` | Session persistence |
| `TestLoginUI` | UI elements verification |
| `TestAlternativeAuth` | Alternative sign-in options on the login page |
| `TestLoginAccessibility` | Keyboard navigation, labels |
| `TestLoginConsoleErrors` | No browser console errors on login |

### Registration Tests

| Test Class | Description |
|------------|-------------|
| `TestRegistrationFormValidation` | All fields required |
| `TestUsernameValidation` | Username constraints |
| `TestEmailValidation` | Email format validation |
| `TestPasswordValidation` | Password complexity rules |
| `TestDuplicatePrevention` | Duplicate email/username |
| `TestRegistrationSuccess` | Success flow |
| `TestRegistrationUI` | UI elements |

## Visual regression baselines

`backend/tests/e2e/test_visual_regression.py` takes a full-page screenshot of five
surfaces (gallery, file detail, speakers, the Settings modal, the chat trace panel) in
both light and dark themes, and compares each against a committed PNG under
`backend/tests/e2e/__screenshots__/`. A run fails when more than `DIFF_TOLERANCE`
(0.50%) of pixels differ.

### Refreshing a baseline: use the script

```bash
./scripts/test/e2e/update-visual-baselines.sh --reason "settings modal redesign"

# one surface only — the usual case
./scripts/test/e2e/update-visual-baselines.sh --reason "trace rows regrouped" --surface chat_trace

# non-interactive (a backgrounded shell has no tty to confirm on)
./scripts/test/e2e/update-visual-baselines.sh --reason "..." --yes

./scripts/test/e2e/update-visual-baselines.sh --help
```

It brings up an isolated stack (`--fresh visual --port-offset 100 --with-mock-llm`),
imports the **neutral seed corpus** into it (below), **asserts the library is exactly
that corpus**, captures, prints a
per-surface old-vs-new percentage with the actual/diff images written to a
`/tmp/ot-visual-baselines/<timestamp>/` directory it names, asks you to confirm, writes a
provenance sidecar per image, and stops the stack again. `--keep` leaves it running
(useful for the verification re-run it prints); `--destroy` also removes its volumes;
`--rebuild` destroys the project *before* starting, for a pristine stack.

### What keeps a baseline honest

- **A neutral, licensed seed corpus.** Every committed baseline is a public image, so the library
  it photographs is the fixed slice of the demo seed bundle named in
  `scripts/test/e2e/visual-seed-corpus.json` (public-domain items, imported with precomputed
  transcripts so nothing is transcribed). Point the wrapper at the bundle with
  `DEMO_SEED_BUNDLE=/path/to/bundle`; a bundle of another version is refused until the corpus file
  is updated on purpose.
- **The library must equal the corpus.** Before photographing, the wrapper requires every seed file
  exactly once, `completed`, and nothing else, because a gallery baseline silently encodes however
  many files the capture stack held. It names the remedy
  (`./opentr.sh fresh-destroy visual --yes`, or `--rebuild`) when it refuses.
- **No `UPDATE_SCREENSHOTS=1`.** That variable is the raw mechanism the test module implements and
  is not the supported path: against a shared dev stack it records that library's content as the
  reference image.
- **The script refuses unsafe targets**: the shared dev stack's ports, a live compose project, a
  capture port owned by another project, and a stack with no bind mount of this checkout at `/app`
  (prod overlays serve pre-built images, so a capture there photographs the published UI). The
  port and surface constants are read out of `test_visual_regression.py` and `opentr.sh` at run
  time, and `backend/tests/unit/tooling/test_visual_baseline_update_tool.py` asserts every check is
  actually invoked.
- **Provenance per surface.** Each accepted baseline gets a JSON sidecar at
  `backend/tests/e2e/screenshot-provenance/<surface>-<theme>.json` with the reason, the commit,
  whether the tree was dirty, and how much the image changed. Commit the PNG and its sidecar
  together. The sidecar lives outside `__screenshots__/` because the release gate
  `visual-baselines-fresh` reads that directory's git history.

### Do not widen `DIFF_TOLERANCE`

`_visual_diff.py` argues the point itself: a tolerance that absorbs known noise is a
tolerance that cannot also catch a small real change. Non-determinism is removed at the
source instead — masking volatile regions, capturing the *element* rather than the
viewport, and pinning masked chips to a constant width so their digit count cannot
reflow the panel. After those fixes, two captures whose chip text was forced to `"9"`
and to `"1234567 kept · 987654321 dropped"` are identical to **0.0000%**.

## Test quality: a test that cannot fail is worse than no test

It buys false confidence and hides the defect it was written to catch. This repo has
shipped every variant of that, so four tools now check for it — and each was calibrated
against a real instance found here (issue #431).

```bash
python3 scripts/guards/audit-tests.py backend/tests   # AST detectors (--list prints them), exits 1 on new offenders
cd frontend && npm run test:audit              # the vitest sibling
npm run test:audit:selftest                    #   ...and ITS self-test
python3 scripts/test/analyze-test-timing.py <junit.xml> [--baseline baseline.xml]
./scripts/test/run-mutation-tests.sh --module spans # opt-in, never in the gate or CI
```

### The shapes the auditors reject

| detector | why it matters |
|---|---|
| `permissive-status` | `assert code in (200, 403)` accepts success *and* authorization failure. One real case accepted `400` — literally "could not export" — in a super-admin export test. |
| `conditional-only` | every assertion inside an `if` with no `else` is vacuous whenever the condition is false, and nothing reports it. |
| `conditional-skip` | `if cond: <asserts> else: pytest.skip()` *looks* honest, but a guard that can never be true is a permanent skip. The only test of `GET /tasks/{task_id}` skipped on every run for 11 months this way, while the endpoint returned a hardcoded progress value. |
| `no-assertion` | "it did not raise" is an assertion only when written as one — use `tests/fixtures/helpers.does_not_raise`, whose reason string is mandatory. |
| `failure-masking` | `except ...: pytest.skip()` turns a *failure* into a *skip*, so a genuine regression reads as "skipped" forever. |
| `mock-heavy` / `mock-only` | asserting mock wiring instead of behaviour. A client that built a perfect request and dropped the response passed nine such tests. |
| `fixture-named-test` | a `@pytest.fixture` named `test_*` never runs as a test but corrupts every count of tests-without-assertions. |
| `external-service-mock` | a test whose **id claims integration with a service that is actually substituted**. See the convention below. |
| `readiness-probe-target` | a health/readiness probe aimed at a **hardcoded** host/port instead of the stack under test. `wait_for_bench_backend_health` polled `opentranscribe-backend` — the *dev* stack — so the bench stack's readiness wait reported "healthy" whenever dev was up, green-lighting a benchmark against a stack that might not exist. |

Allowlists live beside each auditor, keyed `file::test::category` with a **mandatory written
reason**. The category is part of the key on purpose: keyed by test alone, one entry
exempted a test from all six detectors at once.

**Run the self-test after touching any detector.** It caught two detectors in *each*
auditor that matched nothing at all — reporting zero findings, which is indistinguishable
from a clean suite. A new detector needs a must-fire case and a must-stay-clean case.

### The real-vs-stand-in convention

**"Ran against the real engine" and "ran against a stand-in" must be different test ids.** A
stand-in is never quietly substituted under the same id.

Twelve tests for an OpenSearch `delete_by_query` body once passed without ever reaching
OpenSearch: no stack was up, so they ran against a well-built in-memory stand-in, under ids
that read as real-engine coverage. Nothing was *wrong* with the stand-in — it cannot simply
prove that OpenSearch 3.4 executes that `bool`/`filter`/`range` body, and the suite was green
on an assumption about the engine. Under one id, that is invisible to JUnit history and to
`analyze-test-timing.py`.

So:

- **using a stand-in is fine** — name or locate the test honestly (`tests/unit/`, a `fake_*`
  fixture) and `external-service-mock` stays silent;
- **claiming the real service is a declaration**, and the auditor holds you to it. A claim
  counts when it comes from a marker or env gate (`@pytest.mark.integration`,
  `@pytest.mark.needs_opensearch`, `skipif(SKIP_OPENSEARCH, …)`, a module `pytestmark`), from a
  realness word in the test's own name (`real`, `live`, `actual`, `end_to_end`), or from the
  module path (`tests/integration/`, `tests/e2e/`);
- **on CI, skip explicitly with a reason.** Never silently pass, and never swap the stand-in in
  under the same id.

The service's own name in a test id is deliberately **not** a claim — it names the subject, not
the engine. `test_blacklist_token_redis_unavailable_fails_secure` is a correct unit-test name,
and counting that tier fired on 20 honestly-named tests.

Substitution is detected through the fixture graph, not just the test body: the suite above
installed its stand-in in a fixture called `fake_index`, which names no service, so reading
only the test body (no `patch` call at all) or only the parameter name saw nothing. The auditor
resolves a fixture's own `patch`/`monkeypatch` targets and inherits them transitively — 388
tests in this tree substitute a service and **264 are visible only that way**.

### Two calibration traps

Both cost a debugging cycle, and both make an auditor over-report by a third:

- Playwright's `expect()` and Testing Library's `getBy*`/`findBy*` **throw** — they *are*
  assertions. Miss that and a third of the E2E/component suite reads as assertion-free.
- `expect.arrayContaining(...)` is a matcher **argument**, not an assertion head.

### The shell scripts are tested too

`backend/tests/unit/tooling/test_shell_expansion_guards.py` asserts that every `$VAR` expansion in
`opentr.sh` and `scripts/lib/common.sh` is **defaulted** — `${VAR:-x}`, or `: "${VAR:=}"` in the
`opentr.sh` prologue. Both scripts run under `set -uo pipefail`, so an unguarded optional
`.env` variable is not a style nit: it is a hard abort. `common.sh` read a bare
`[ -n "$GPU_DEVICE_ID" ]` while `opentr.sh` defaulted five *other* optional variables and not
that one, so `./opentr.sh` died with `GPU_DEVICE_ID: unbound variable` in **any checkout
without a `.env`** (for example a fresh clone or a second checkout, since `.env` is gitignored).

It is static (a parse, not an execution), so it costs milliseconds and runs in the fast unit
suite before anything tries to start a stack. Exemptions live in a `_ALLOWLIST` dict keyed
`<script>::<VAR>` with a mandatory reason, and a **stale entry fails** — default the variable,
delete the line.

Precision matters more than reach here, and three shapes each produced a false positive in a
draft: an escaped `\$USER` in help text (printed as instructions, not expanded), a `$VAR` inside
single quotes, and a `$VAR` named in a comment. `${#VAR}` and `${VAR%…}` are **not** guards —
both still abort under `set -u`. Positional parameters are out of scope by design: a missing
argument wants a usage message, not a default.

### Timing: look for barriers, not slow tests

`analyze-test-timing.py` reports wall clock vs Σ durations, effective parallelism,
per-`xdist_group` totals, and duration **clusters**. Unrelated tests from several files
sharing a sub-second band is a released lock queue, not a coincidence — that is how a
single worker was found owning 81% of the wall clock. A test named
`test_timing_unauthorized`, one GET asserting 401, took 40.56 s; no such test contains 40
seconds of work.

Profile before theorising. `python -m cProfile -o out.prof -m pytest <test>` found a
71-second `time.sleep` inside a Redis retry policy in one pass, after two plausible
hypotheses had each cost a full measurement cycle.

### Mutation testing

Coverage says a line **ran**. Mutation testing says the suite would **notice** if the line
were wrong: it edits the source (flips `<` to `<=`, drops an `and`, returns `None`) and
re-runs the tests. A surviving mutant is a line the suite executes and asserts nothing
about — for a security predicate, a control that can be deleted with the suite still green.

Scoped to six security-critical modules. The first run on the PII-masking module found
that flipping `char_start < last.char_end` to `<=` survived, meaning nothing decided
whether two *exactly adjacent* redaction spans merge into one placeholder or stay two.

A survivor is a finding: add the missing assertion, or conclude the line is dead and
delete it. **Never loosen a test to kill one.** Survivors inside log lines and error
strings are noise — judge by whether a real caller could observe the difference.

## Writing Tests

### Unit Test Example

```python
import pytest
from fastapi.testclient import TestClient

def test_login_success(client, normal_user):
    """Test successful login returns tokens."""
    response = client.post(
        "/api/auth/token",
        data={"username": normal_user.email, "password": "password123"},
    )
    assert response.status_code == 200
    assert "access_token" in response.json()
```

### E2E Test Example

```python
import pytest
from playwright.sync_api import Page, expect

class TestMyFeature:
    def test_feature_works(self, authenticated_page: Page):
        """Test feature with logged in user."""
        authenticated_page.click("#feature-button")
        authenticated_page.wait_for_selector("#result")
        expect(authenticated_page.locator("#result")).to_be_visible()
```

## Available Fixtures

### Unit Test Fixtures

| Fixture | Description |
|---------|-------------|
| `db_session` | Database session with transaction rollback |
| `client` | FastAPI TestClient |
| `normal_user` | Created normal user |
| `admin_user` | Created admin user |
| `user_token_headers` | Auth headers for normal user |
| `admin_token_headers` | Auth headers for admin user |

### E2E Test Fixtures

| Fixture | Description |
|---------|-------------|
| `page` | Fresh Playwright page |
| `login_page` | Page navigated to login |
| `authenticated_page` | Already logged in as admin |
| `auth_helper` | Login/logout/register helper |
| `api_helper` | Backend API call helper |
| `console_errors` | Captured browser console errors |
| `base_url` | Frontend URL (localhost:5173) |
| `backend_url` | Backend URL (localhost:5174) |

### How the media fixtures were made: exact ffmpeg commands

Run from the repository root, with `test_videos/test_ai_video.mp4` present:

```bash
# sample_short.wav — 10 s from t=5s, mono / 16 kHz / s16le, metadata stripped
ffmpeg -hide_banner -v error -y -ss 5 -t 10 -i "test_videos/test_ai_video.mp4" \
  -vn -ac 1 -ar 16000 -c:a pcm_s16le -map_metadata -1 \
  backend/tests/fixtures/media/sample_short.wav

# sample_short.mp4 — 5 s from t=5s, heavily compressed, metadata stripped
ffmpeg -hide_banner -v error -y -ss 5 -t 5 -i "test_videos/test_ai_video.mp4" \
  -vf "scale=320:180,fps=15" -c:v libx264 -preset veryslow -crf 32 -pix_fmt yuv420p \
  -c:a aac -b:a 32k -ac 1 -ar 16000 -movflags +faststart -map_metadata -1 \
  backend/tests/fixtures/media/sample_short.mp4
```

`fox_speech.wav` comes from FFmpeg's `flite` source (needs an FFmpeg built with libflite, which
the backend images deliberately are not), bit-exact so a rerun reproduces the same bytes
(sha256 `3011aae524b5bcc881845ba7f36798c3f36de3ff4f6a9c66b891531dbfd86eae`, FFmpeg 6.1.1):

```bash
ffmpeg -hide_banner -v error -y \
  -f lavfi -i "flite=text=the quick brown fox jumps over the lazy dog:voice=slt" \
  -t 5 -ar 16000 -ac 1 -c:a pcm_s16le -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/fox_speech.wav
```

`vp9_opus.webm` needs libvpx and libopus, which a distro FFmpeg has and the backend images do
not. Bit-exact (sha256 `9ab9b9c389c8a0fd71e04bc5cafdc39db39ffffdd6690d678fca98f402929125`,
FFmpeg 6.1.1), from `sample_short.mp4`:

```bash
ffmpeg -hide_banner -v error -y -i backend/tests/fixtures/media/sample_short.mp4 \
  -c:v libvpx-vp9 -pix_fmt yuv420p -deadline good -cpu-used 4 -b:v 50k \
  -c:a libopus -b:a 24k -ar 48000 -ac 1 \
  -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/vp9_opus.webm
```

`tone.ogg` and `tone.opus` need libvorbis and libopus. Bit-exact (sha256 `d08c2f7f06f1e344734b746dfc655b12a01b5c9ab78d1be9cf53e5565f6b6215`
and `d6fbbedfcc0f743b25b4a2da3409d91a6e7c3ffe8381bb4f6773787699b80745`, FFmpeg 6.1.1):

```bash
ffmpeg -hide_banner -v error -y -f lavfi -i "sine=frequency=440:duration=0.5:sample_rate=16000" \
  -ac 2 -c:a libvorbis -q:a 0 -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/tone.ogg
ffmpeg -hide_banner -v error -y -f lavfi -i "sine=frequency=440:duration=0.5:sample_rate=16000" \
  -ac 1 -ar 48000 -c:a libopus -b:a 16k -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/tone.opus
```

`hevc_aac.mp4` and `theora_vorbis.ogv` need libx265, libtheora and libvorbis, which a distro FFmpeg has
and the pinned build does not. Bit-exact, from `sample_short.mp4` (sha256 `cfc20ff5d6ec7bd79ee6b5f91d089ea2d382555352a923223cdabbee78aa75dd`
and `f91d7af1bd3f8b959c22a90c609497a6c777d710d58f9b0f8595706a0a3a55d0`, FFmpeg 6.1.1, reproduced twice):

```bash
ffmpeg -hide_banner -v error -y -i backend/tests/fixtures/media/sample_short.mp4 \
  -c:v libx265 -preset medium -crf 32 -tag:v hvc1 -x265-params log-level=error:frame-threads=1:pools=1 \
  -pix_fmt yuv420p -c:a aac -b:a 32k -movflags +faststart -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/hevc_aac.mp4
ffmpeg -hide_banner -v error -y -i backend/tests/fixtures/media/sample_short.mp4 \
  -c:v libtheora -q:v 4 -c:a libvorbis -q:a 2 -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/theora_vorbis.ogv
```

`-map_metadata -1` drops the source container tags, so no title/author/device strings from the
original video leak into a committed fixture (and metadata-extraction tests see a clean slate).
The `t=5s` offset was chosen after checking `volumedetect` across the clip — every 5 s window has
real audio, so there is no leading silence.

### How the transcript fixture shapes were chosen: `sample_transcript.json`

Nothing here was invented; every key exists in the pipeline or the ORM.

- **`segments[]`** is the *processed-segment* dict — the contract between
  `app/tasks/transcription/speaker_processor.py:process_segments_with_speakers` (producer) and
  `app/tasks/transcription/storage.py:save_transcript_segments` (consumer). Hence `start` / `end`
  (not the `start_time` / `end_time` column names), plus `text`, `speaker`, `speaker_id`, `words`,
  `confidence`, `is_overlap`, and on the overlap pair `overlap_group_id` / `overlap_confidence`
  (set by `mark_overlapping_segments`). A test can pass this list to `save_transcript_segments`
  directly, or map it onto `app/models/media.py:TranscriptSegment` columns itself.
- **`words[]`** uses `{"word", "start", "end", "score"}` — the normalisation
  `save_transcript_segments` in `storage.py` applies (`score` falls back to faster-whisper's `probability`). Word text keeps
  the leading space faster-whisper emits, and `"".join(w["word"] for w in words).strip() == text`
  holds for every segment, matching the frozen real inference in
  `../boundary/karpathy_10m.rawinfer.json`.
- **`speakers[]`** mirrors the `Speaker` rows `speaker_processor.create_or_get_speaker` inserts
  (the `Speaker` model in `app/models/speaker.py`): `name` is the raw diarization label, plus `display_name`,
  `suggested_name`, `suggestion_source`, `verified`, `confidence`. The two speakers are
  deliberately different: `SPEAKER_00` is verified with a `display_name`, `SPEAKER_01` is
  unverified with only an AI suggestion — so speaker-status and label-resolution paths both have
  a case.
- **`media_file`** holds the columns `storage.py:update_media_file_transcription_status` writes on
  completion (`status="completed"`, `duration`, `language`, `whisper_model`, `diarization_model`,
  `embedding_mode`, `asr_provider`, `asr_model`, `diarization_disabled`) plus the upload-time
  technical metadata for the WAV. `duration` is the speech extent (`max(end)`), which is what
  the app stores only when no container duration could be probed; since issue #969 a probed
  duration (10.0 s here) is kept.

#### Two things it deliberately does **not** contain

- **`speaker_id` is `null` on every segment.** It is an integer FK assigned at insert time; a
  fixture cannot know it. Insert the `speakers` first, then map `segment["speaker"]` (equal to
  `Speaker.name`) to the new row ids — exactly the `dict[label] -> id` that
  `create_speaker_mapping` returns.
- **No display fields.** `formatted_timestamp`, `display_timestamp`, `speaker_label`,
  `resolved_speaker_name`, `computed_status`/`status_text`/`status_color` are computed at read
  time by `app/services/files/formatting_service.py` and `SpeakerStatusService` and are never stored,
  so freezing them here would only create drift.

#### The transcript text is synthetic

The dialogue is hand-authored, **not** an ASR transcription of `sample_short.wav`. The clip is
single-voice narration, and the fixture needs ≥2 speakers for speaker tests, so the two could not
be made to agree. Use `sample_transcript.json` for anything shape- or speaker-driven, and
`sample_short.wav` for anything that actually runs audio through a decoder; only assert on their
correspondence if you first regenerate the transcript from a real run.

## Test Credentials

- **Admin user:** `admin@example.com` / `password`
- **Test users:** Created with unique UUIDs to avoid conflicts

## CI/CD Integration

GitHub Actions (`.github/workflows/pre-commit.yml`) runs the pre-commit hooks, the backend
unit/API suite (job "Backend Tests (pytest)", against a fresh Postgres with
`requirements.txt` plus `requirements-test.txt`) and the frontend suite. The frontend suite runs once per PR, as the
push-stage `frontend-build` hook in the pre-commit job's pre-push leg (svelte-check, vitest with the
coverage floors, both test auditors, the vite build); the required check "Frontend Unit Tests
(Vitest)" reports that leg's result and runs nothing itself. ESLint runs once per push, in
`guard-eslint-ratchet` (`frontend-build` passes `--no-eslint`).
The complete suite, including E2E, needs the live stack and runs locally — see
`./scripts/test/run-integration-tests.sh` and `./scripts/test/run-dev-tests.sh` above.

### How the CI jobs are split

The suite is large, so CI runs it in parallel pieces. Every
test and every hook still runs; only the wall clock changes.

- **Backend tests are sharded** into 8 matrix legs ("Backend test shard N/8") with
  [pytest-split](https://jerry-git.github.io/pytest-split/) (`--splits 8 --group N`,
  `duration_based_chunks`), each leg still running pytest-xdist inside. The groups are
  balanced from `backend/.test_durations` (per-test seconds). **A stale file only unbalances
  the legs; it can never drop a test.** Refresh it after large test additions, from a quiet
  checkout with a database (use `-n auto`, not a fixed count):

  ```bash
  cd backend && python -m pytest tests --store-durations --durations-path .test_durations -n auto
  ```

  The command writes one compact JSON object; re-sorting the keys and putting one entry per
  line keeps the diff reviewable.
- **Sharding is proven lossless on every PR.** The "Backend full collection (shard proof)" job
  collects the whole suite once, each leg records the node ids it selected
  (`backend/tests/shard_manifest.py`), and `scripts/guards/check_shard_coverage.py` fails
  unless the legs are disjoint and their union is exactly the full collection.
  `backend/tests/unit/tooling/test_ci_sharding.py` pins the same property over a synthetic suite with
  the real library, and that the matrix lists every group.
- **The required checks keep their names.** `Backend Tests (pytest)` and `Run Pre-commit
  Hooks` are now aggregate jobs that are green only when every leg passed (plus, for the
  backend, the shard proof and the merged coverage clearing the `fail_under` floor in
  `backend/pyproject.toml`). Per-leg coverage is not enforced, because one leg executes only
  a fraction of `app/`.
- **Pre-commit runs its two hook tiers in parallel legs** (`pre-commit` and `pre-push`
  stages), each with its own cache of the hook environments keyed on the hash of
  `.pre-commit-config.yaml` ([actions/cache](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching)).
- Runs for a superseded commit are cancelled (`concurrency`), and the pip cache is keyed on
  `requirements.txt` and `requirements-test.txt`.

The fixed install and collection costs, not the tests, dominate each leg; shrinking them (a
prebuilt CI image, a collection cache) is the next lever.

Three further cuts, wired in `pre-commit.yml` and pinned by `test_ci_sharding.py`:

- **apt cache.** The two backend jobs cache the downloaded `.deb` files (`actions/cache` on
  `~/apt-archives`, installed with `-o Dir::Cache::archives`); `apt-get update` still runs.
- **mypy cache.** The pre-commit legs cache `.mypy_cache`, keyed on the backend requirements and
  the hook config (mypy's incremental cache is safe to restore stale).
- **No frontend hooks on a backend-only PR.** The `changes` job gates the pre-commit legs: when
  the frontend filter does not match, the hooks listed in the workflow's `FRONTEND_ONLY_HOOKS`
  are passed to pre-commit's `SKIP`, so npm and the vite build are not run. The filter also
  matches `.pre-commit-config.yaml` and `scripts/guards/**`, so changing a hook still runs it.

To compare timings after a change, use the PR's runs:

```bash
gh run list --workflow pre-commit.yml --limit 10 --json databaseId,conclusion,startedAt,updatedAt
gh run view <id> --json jobs   # per-job and per-step startedAt/completedAt
```

The slowest "Backend test shard N/8" sets the wall clock.

To add a shard, change `--splits`, the `group` list and the manifest names in the workflow
together; `test_ci_sharding.py` fails if they disagree.

## Python ratchet guards

The guards in `scripts/guards/` count one class of problem and compare it with a committed file.
Debt lives in `scripts/guards/baselines/<guard>.txt` and only shrinks (`--tighten` lowers it;
never raise a value). What is legitimate forever lives in `scripts/guards/allowlists/<guard>.txt`
(same `key<TAB>value<TAB>reason` format): the reason must be a real sentence that starts with a
class tag (`applied-history`, `stub-gap <upstream issue URL>`, `extension-seam`,
`test-observation`, `bootstrap-before-settings`, `single-file-installer`, `intentional-parallel`),
a stale entry fails, and `--tighten` never edits an allowlist.

- **Broad except** is keyed `path::qualname#n` (one entry per handler), so fixing one swallow and
  adding another in the same file cannot cancel out.
- **`type: ignore`**: `check_suppressions.py` counts reasoned ignores per `path::code`
  (`baselines/type_ignore.txt`), and `check_hidden_mypy.py` (push stage, whole-tree, about three
  minutes) strips every ignore from a temporary copy of `backend/`, runs the pinned mypy and
  ratchets the errors they hide (`baselines/hidden_mypy.txt`). One ignore can hide many errors.
- **Declared vs imported dependencies**: the `guard-deptry` hook (push stage) runs
  `deptry app alembic --config deptry.toml` from `backend/` and fails on an unused, missing,
  transitive or dev-only Python dependency, comparing the imports under `backend/app` and
  `backend/alembic` with `backend/requirements.txt`. It is not a
  ratchet: there is no baseline, and every ignore and package-to-module mapping in
  `backend/deptry.toml` carries its reason.
- **Living-doc references**: `check_doc_references.py` (`guard-doc-references`) fails when a
  `CLAUDE.md`, a page under `docs-site/docs/`, a `README*` or a `docs/*.md` names a repo path or
  dotted module path that no longer exists. An intentional mention of a removed path goes in
  `scripts/guards/allowlists/doc_references.txt` with a reason. Rename a file and this hook names
  every doc that still points at the old path.
- **`scripts/` tooling** (guards, lib, audit_tests) is type-checked by `check_scripts_mypy.py`
  against `baselines/scripts_mypy.txt`.
- The mypy plugin `pydantic.mypy` is enabled in the root config.
- **Unused global CSS**: `check_unused_css.py` (push stage, about 2 s) fails on a class defined in
  `frontend/src/styles/*.css` or a component `:global(...)` selector that no non-test frontend
  source names. svelte-check only reports unused *scoped* selectors. Classes a dependency renders
  (highlight.js, the date picker, the range slider) are `third-party-dom` allowlist entries.

### SQL layer (ratchet: `scripts/guards/check_sql_layer.py`)

The **repository layer** is `app/db/**`, every `*_queries.py`, `*_query.py`, `queries.py` and
`repository.py` module, and every `repository/` package. `app/models/**` is exempt
from the `text` rule only (`server_default=text(...)`, `postgresql_where=text(...)`).

Outside the layer the guard counts, per file and rule (`path (rule)` in
`scripts/guards/baselines/sql_layer.txt`):

- `orm_query`: `.query(` and `session.get(Model, pk)`;
- `core_builder`: `sqlalchemy.select/insert/update/delete`;
- `text`: `sqlalchemy.text` and `.exec_driver_sql(`;
- `execute`: `.execute/.scalars/.scalar/.stream(arg)`, legal when the argument is a call into a
  repository module (`db.execute(user_queries.find(db))`).

Everywhere, including inside the layer: `connection` (`create_engine`, driver `connect`,
`.driver_connection` outside `db/base.py`, `migration_connection.py`, `migrations.py`,
`probe_engine.py`) and `offset` (`.offset(n)` or `OFFSET :x` in a string; `OFFSET 0` is the planner
fence and is fine). Page by keyset, never OFFSET.

The baseline only shrinks. A site leaves it by moving the statement into a layer module and calling
it; renaming a file to `*_queries.py` without moving its SQL does not count as a fix. After
moving sites run `python3 scripts/guards/check_sql_layer.py --tighten` and commit the baseline.
Never add a line to hide a new site. Handlers in `app/api` are held to the same rule.

### Query bounds (ratchet: `scripts/guards/check_query_bounds.py`)

Counted per file and rule in `scripts/guards/baselines/query_bounds.txt`, anywhere under `app/`
(`app/scripts` excluded; `query_in_loop` is not read in `app/tasks`, `app/db`, `app/startup`):

- `unordered_page`: `.limit(`, `.offset(` or `.fetch(` on a statement whose ORDER BY has no unique key
  (`id`, `uuid`, a `Keyset.order_by()` splat) last. Without it PostgreSQL may return tied rows in a
  different order per run, so a page repeats or loses rows. Probes (`select(1)`, `.exists()`) are exempt.
- `unbounded_read`: `.all()` of a statement with no WHERE, LIMIT or `yield_per`.
- `query_in_loop`: a session call or a repository call handed the session, inside a `for` body or a
  comprehension. Fetch once (`IN`, `ANY`, `selectinload`, one aggregate).

`check_query_bounds.py --sites` lists each finding as `path:line (rule)`. The baseline only shrinks
(`--tighten`); never add a line to hide a new site. It reads one statement through the variables of
its function, but not one built in another function: a filtered `.all()` over a growing table is
still a review question (cap it, page it, or aggregate it).

### Running every fast guard at once

`scripts/dev/lane-check.sh` runs the fast whole-tree guards (the ratchets above, `guard-hidden-mypy`,
`guard-svelte-unused`, `guard-duplicates`, `i18n-parity`, `audit-tests` and the frontend
`test:audit`) in parallel and prints one `PASS`/`FAIL` line per guard, exiting 1 on any failure.
Each guard runs its pre-commit hook's own `entry`, read from `.pre-commit-config.yaml`, so the two
cannot drift; a renamed hook makes it exit 2. It is not pre-commit, so it never stashes the
working tree. `--only`, `--skip` and `--list` select guards.
It runs no build, no `bandit -r` and no test suite: it is the pre-report check, not the gate.

### Redis in the integration gate

`scripts/test/run-integration-tests.sh` resolves the live stack's Redis host port and password from the
stack's own containers and hands `REDIS_HOST`, `REDIS_PORT` and `REDIS_PASSWORD` to the
integration, GPU and e2e-smoke phases. A variable you exported yourself wins, and only the missing
ones are filled in, so a shell that exported just `REDIS_PORT` for a `--fresh` stack still gets the
password. The unit and FIPS phases run with every `REDIS_*` variable and `CELERY_BROKER_URL`
unset, even if your shell exported them: with them set, about ten memory-path unit tests switch to
the Redis path and fail. A bare `pytest tests/integration` outside the gate still needs the three
variables set by hand.

### Before/after screenshots of a styling change

`scripts/test/e2e/styling-ab.sh` builds a BEFORE and an AFTER copy of `frontend/` from git refs (or the
working tree), serves each with its own Vite dev server against one shared isolated backend, and
compares screenshots and computed styles for every screen in English and Arabic, light and dark.
It refuses to run unless the named `--fresh` stack has a non-zero port offset and answers
`/health`, so it can never be pointed at the live stack. A tree whose `package-lock.json` differs
from the checkout's gets its own `npm ci`. Usage and exit codes are in the header of the script;
the capture code is `backend/tests/e2e/styling_ab.py`.

#### Styling A/B tool: self-check, negative control and traps

Not a pytest suite: `styling_ab.py` (with `styling_screens.py`, the screen manifest, and the shared
`_visual_capture.py`) compares two frontends screen by screen, and `scripts/test/e2e/styling-ab.sh` is the
one command. It photographs
68 screens x 4 variants (`en-light en-dark ar-light ar-dark`) and diffs **computed styles of every
visible element** as well as pixels, because a 2 px padding change on one button is far below any
pixel tolerance of a full page.

```bash
# 1. The lead starts an ISOLATED stack (never the live one; the script refuses offset 0):
./opentr.sh start dev --fresh styling --port-offset 200 --seed-benchmark --with-mock-llm
#    wait until every seeded file has left "processing"

# 2. Self-check: before == after on one server. Must pass `zero` (this is the noise floor).
scripts/test/e2e/styling-ab.sh --lane noise --base HEAD --selfcheck --stack styling

# 3. Negative control: injects a +1px .btn padding on AFTER. Must FAIL on every screen with a .btn
#    and list padding-left / padding-right; the last line must read "NEGATIVE CONTROL OK".
scripts/test/e2e/styling-ab.sh --lane negctl --base HEAD --negative-control --stack styling

# 4. A real comparison: base git ref vs the working tree (a snapshot, rsync'd), pass rule `zero`.
scripts/test/e2e/styling-ab.sh --lane p0 --base master --after WORKTREE --mode zero --stack styling
#    --after <ref> compares two refs; --screens 'login,settings-*'; --variants en-light,ar-dark
#    --mode intended reports changes (changes.txt) instead of failing; --control a,b must still be zero
```

Output goes to `${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/styling/ab/<lane>/` (override with `STYLING_AB_WORK_ROOT`) (not `/tmp`, which is cleaned mid-session):
`before/ after/ diff/` PNGs named `<screen>__<variant>.png` (the diff is the AFTER image in grey with
differing pixels in magenta), `summary.json`, `changes.txt` (`property: before -> after (N elements;
screens ...)`, the list a lane's commit body quotes) and a console table. Exit 0 pass, 1 differences or
ERROR rows, 2 misuse, 3 precondition unmet. `SKIP` rows (a manifest `skip_reason`, or a section the
seeded admin cannot see) never fail a run but are printed; read them.

How it works: the wrapper builds `frontend/` for each side (`git archive`, or an rsync snapshot for
`WORKTREE`), links the worktree's `node_modules` (refusing if `package-lock.json` differs), copies the
gitignored `static/fonts`, and starts one Vite dev server per side on `5291+N` / `5292+N` (Node 26,
`nice -n 19`) with `VITE_API_PROXY_TARGET` at the ONE shared backend, so data is identical. Captures
are interleaved (A then B per screen). The EXIT trap `kill -TERM`s only the PIDs it started.

Requirements: `settings-*` screens need `data-section={item.id}` on the SettingsModal `.nav-item`
(the translated label cannot be selected in `ar`); without it those screens report ERROR with that
message. `chat` is skipped until a provider is configured.

States the seeded stack cannot show are reached by answering the page's own requests, never by
writing to the stack: `patch:<url regex>|<json>` merges fields into the real GET answer (a file that
is "shared", a speaker with suggestions), and `fixture:<url regex>|<file>` answers every matching
GET with a whole JSON file from `styling_fixtures/` when there is no row to merge into (speaker
clusters, a shared profile, inbox suggestions). Both register a Playwright `page.route`, so follow
them with `reload:page`: the page fetched before the route existed. A fixture file copies its
endpoint's serializer key for key; `test_speaker_fixtures_have_exactly_the_keys_their_serializers_send`
fails when the serializer gains or loses a key.

A screen's last `wait:` target must still be on the page AFTER the screenshot, or the screen is ERROR,
not PASS. A full-page capture lays the page out at its full height, which fires `resize`, and a menu
that closes on resize (SegmentSpeakerDropdown's body portal) was absent from the PNG while its `wait:`
had passed: two menu-less pages compared as "no difference". Give such a screen `full_page=False`.

`settings-*` screens wait for the gallery's own first load (`GALLERY_READY`: GalleryGrid's
`gallery-files-loaded` oracle, or its empty or error state) before opening the modal, so the skeleton
never swaps for cards behind the backdrop mid-capture. In `zero` mode a screen that passes only on a
retry is printed as flaky WITH the reason each discarded attempt failed (`retry_reasons` in
`summary.json`: the error, or the pixel share and which properties moved on which elements).
The reason also names:
- the root of any subtree present on one side only (`subtree body:1>div:1>div:9 (after only)`):
  an element inserted before a same-tag sibling renumbers that sibling's whole subtree, so a
  toast shown on one side once read as "the settings `aside` vanished" when nothing had moved;
- every request Playwright saw fail (`requests failed: GET /api/... net::ERR_...`), because a
  failed fetch puts that panel's error state on one side only.

Each discarded attempt's PNGs and snapshots are kept in `<out>/attempts/` for inspection.
Unit tests for the pure parts:
`backend/tests/unit/tooling/test_styling_ab.py`. The axe surface for the shared-component fixture
(`/a11y-fixtures/ui-kit`, surfaces `ui-kit` and `ui-kit-ar`) is in `test_a11y.py`.

## Frontend static checks

Run in `frontend/`. Each one fails the gate; none of them is report-only.

| Command | What it checks | Where it runs |
|---|---|---|
| `npm run lint` | ESLint, untyped (`eslint.config.js`) | commit stage (`frontend-check`); at push stage and in CI the same lint runs once inside `guard-eslint-ratchet` |
| `npm run lint:types` | type-aware typescript-eslint: unhandled promises, async callbacks in void slots, non-exhaustive switches (`eslint.typed.config.js`) | push stage (`eslint-typed`), CI |
| `npm run lint:css` | Stylelint over `src/**/*.css` and Svelte `<style>` blocks, ratcheted per file (`scripts/guards/baselines/stylelint.txt`) | commit stage on staged files, push stage whole tree, CI |
| `npm run check` | svelte-check (types) | commit stage, CI |
| `npm run test:coverage` | vitest plus the coverage floors in `vitest.config.ts` | push stage (`frontend-build`), CI's pre-push leg; the commit stage runs `vitest related` |
| `python3 scripts/guards/check_nuia_ratchet.py` | `noUncheckedIndexedAccess` (`frontend/tsconfig.ratchets.json`, one svelte-check run shared with `guard-svelte-unused`): array and record lookups must handle the missing case; production code at zero, test files baselined per file (`scripts/guards/baselines/nuia.txt`) | push stage (`guard-nuia`), CI |
| `python3 scripts/guards/check_knip.py` | knip (dead files, exports, dependencies) and madge (import cycles), ratcheted | push stage (`guard-knip`), CI |

Two frontend conventions are enforced by tests rather than by a linter:

- **No interactive control inside another one.** `components/nestedInteractive.convention.test.ts`
  walks the compiled AST of every component and fails when an element whose role presents its
  children as flat text (`button`, `link`, `tab`, `checkbox`, `switch`, `radio`, `option`, the
  `menuitem` roles) contains a focusable control (axe rule `nested-interactive`). The fix is the
  stretched-link pattern: the card is a plain element, its real `<button>` has an `::after` that
  covers the card, and the inner controls sit above it. A component that renders a button
  internally is not resolved by the walk; the e2e axe scan (`backend/tests/e2e/test_a11y.py`,
  accepted findings in `backend/tests/e2e/a11y-allowlist.txt`) catches that case.
- **Colours come from role tokens.** `check_style_literals.py` (`guard-style-literals`) ratchets
  colour and length literals that belong in design tokens, per file against
  `scripts/guards/baselines/style_literals.txt`; the token roles (text, surface, status, focus
  ring, highlight, media scrim, on-solid wash) are listed in `frontend/src/styles/CLAUDE.md`.
  Field borders use `--control-border` and focus rings `--focus-ring-color`, so both meet 3:1
  against their surface in each theme.

The typed lint is split from `npm run lint` because building the TypeScript program takes
minutes; editors and the commit stage keep the fast config. The coverage floors only go up:
raise them when coverage rises, with `FLOOR_TABLE` in `backend/tests/unit/tooling/test_frontend_coverage_gate.py`.

## Debugging Tips

1. **Use `--headed` flag** to watch browser tests
2. **Add `page.wait_for_timeout(5000)`** to pause and inspect
3. **Use `--video retain-on-failure`** to keep a recording of a failing run
4. **Use `--screenshot only-on-failure`** for failed test screenshots
5. **Check browser console** with `console_errors` fixture
