---
---

# Testing

OpenTranscribe has comprehensive testing at multiple levels: unit tests, integration tests, and end-to-end browser tests.

## The bar, and where it does not apply

**Production code ships with tests that would actually fail if the code were wrong.** Not tests
that execute the code — tests that *notice*. The difference is the subject of
[Test quality](./test-quality.md#test-quality-a-test-that-cannot-fail-is-worse-than-no-test) below, and it is not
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
[Performance Tuning](../operations/self-hosted-llm.md#llm-throughput)).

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

Visual regression baselines: see [Visual regression baselines](./visual-baselines.md).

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

Python ratchet guards, Frontend static checks: see [Ratchet guards and static checks](./ratchet-guards.md).

## Debugging Tips

1. **Use `--headed` flag** to watch browser tests
2. **Add `page.wait_for_timeout(5000)`** to pause and inspect
3. **Use `--video retain-on-failure`** to keep a recording of a failing run
4. **Use `--screenshot only-on-failure`** for failed test screenshots
5. **Check browser console** with `console_errors` fixture
