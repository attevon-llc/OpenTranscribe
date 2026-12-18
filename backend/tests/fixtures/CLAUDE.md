# backend/tests/fixtures — fixture plugin loading, chat suites, mock providers, document export, playback matrix

## How fixture plugins load (pytest_plugins, conftest visibility, run identity)

- **Subdirectory-conftest fixtures vanish from a mixed file selection (issue #454, pytest 9.1).**
  `pytest tests/unit/a.py tests/b.py tests/unit/c.py` used to give
  `fixture 'run_in_clean_process' not found` — **3 setup ERRORS, not failures**, so the
  fail-closed-environment and Celery-reliability guards silently stopped running. Mechanism:
  pytest ≥ 9.1 matches a conftest's fixtures to tests by **collector-node object identity**
  (`FixtureManager._matchfactories`) and registers each conftest exactly once (`pop` from
  `_pending_conftests`), while `Session.collect` **rebuilds a directory's children** whenever an
  argument ends at a file inside it (`handle_dupes=False`). Leaving a subdirectory and returning
  therefore hangs the later file off a second, unregistered collector.
  **The `__init__.py` asymmetry is NOT the cause** — a minimal repro errors identically with
  both, neither, or either present, and `tests/api/` (no `__init__.py`) breaks the same way.
  Bisected: 8.4.2 and 9.0.3 clean, 9.1.0/9.1.1 broken, 9.1.1 is newest. Worked around by
  `fixtures/dir_collector_memo.py` (memoises directory collectors; registered from the root
  conftest's `pytest_plugins`) and pinned by `unit/tooling/test_conftest_fixture_visibility.py`, whose
  must-fire control **skips with removal instructions** once upstream fixes it. Confirmed
  victims were `run_in_clean_process` + `revisions_at_or_after` (`unit/conftest.py`) and
  `org_context` + `organizations_capability_on` (`api/conftest.py`).
- **`tests/` must never gain an `__init__.py`.** Prepend import mode would then root
  `tests/conftest.py` at `backend/`, `backend/tests` would never reach `sys.path`, and
  `pytest_plugins = ["fixtures.mock_llm", ...]` dies with `No module named 'fixtures'` — the
  same reason `--import-mode=importlib` is unusable here.
- **A fixture plugin is loaded twice** (`fixtures.<module>` by conftest, `tests.fixtures.<module>`
  by tests), so a top-level random value differs between the copies. Draw per-run values from
  `tests.run_identity.RUN_TOKEN` (enforced by `unit/tooling/test_fixture_plugins_share_run_state.py`).
  The exception is `seed_cache`, loaded as `tests.fixtures.seed_cache` (the name plan modules
  import `Seed` from): `seeded_db` checks `isinstance(PLAN_SEED, Seed)`, which a second module
  object fails, so `fixtures.seed_cache` is refused at import (wave Dec-13: 109 setup errors).

## Chat suites (issue #52; full text: `backend/tests/fixtures/notes/chat-suites.md`)

Unit chat suites need nothing or Postgres; `e2e/test_chat.py` needs the full stack plus an LLM provider; `e2e/test_chat_grounding.py` needs `--with-mock-llm` and covers the invariant that **the citations a user can click are exactly the excerpts the model was given**. Traps: retrieval diagnostics appear only after `_reload_thread()`; persisted citations are a subset of the offered ones (count offered cards DURING the stream). `test_chat_endpoints.py` patches `app.db.session_utils.session_scope` because the streaming service opens its own session.

## Mock LLM provider, no GPU or key (full text: `backend/tests/fixtures/notes/mock-providers.md`)

`scripts/test/mock-llm-server.py` is an OpenAI-compatible server that cans only token generation; retrieval, masking, citations, SSE and usage recording stay real, which is why it beats monkeypatching `LLMService`. Start with `./opentr.sh start dev --with-mock-llm` (never as a bare host process). Fixtures in `fixtures/mock_llm.py`: `mock_llm_url`, `mock_llm_base_url_for_backend` (skips without the container), `mock_llm_completion`, `register_mock_llm_provider` (makes the mock the ACTIVE config, restored on teardown). Scenario models picked by `model` name: `mock-gpt`, `mock-echo`, `mock-empty`, `mock-error`, `mock-slow`, `mock-reasoning`, and the constant `mock-summary-json` / `mock-topics-json` / `mock-speakers-json` (wiring only, measure nothing about quality). Requests are recorded at `<root>/_mock/requests`; clear it at the start of a test. ⚠️ `mock-reasoning` separates thinking only when the request activated it. Each new migration breaks the previous suite's schema-version detection assertion: widen it.

## Mock cloud ASR provider, no GPU or vendor account (full text: same note)

`scripts/test/mock-asr-server.py` is a stdlib Gladia API v2 stand-in (`./opentr.sh start dev --with-mock-asr`); only the transcript is canned and the app's request fields are recorded at `GET /_mock/last-request`. Fixtures in `fixtures/mock_asr.py`; scenarios `ok`, `error`, `malformed`, `upload-reject` via `?scenario=` or `MOCK_ASR_SCENARIO`. Routing needs the per-config `base_url` plus `ASR_ALLOW_PRIVATE_ENDPOINTS=true` (set by `deploy/compose/dev/docker-compose.mock-asr.yml`). Known gap: `integration/test_lite_mode_mocked_providers.py` covers only `ok`; the negative scenarios are unit-tested in `unit/asr/test_gladia_provider.py` and driven by `scripts/release-tests/test-lite-mode.sh`.

## Document export fixtures (issue #1278)

`fixtures/document_export.py` (a `pytest_plugins` entry) is the harness for the DOCX/PDF export:
`DocumentExportHarness` posts the request, then runs `prepare_transcript_document_task` in process
with the test's own session and recorders for storage, presigning and Redis, so a test reads the
BYTES a user would download (`docx_text`, `pdf_text`, `document_text`), never an internal flag.
`fixtures/redaction_export_world.py` is the shared profane, redactable file and policy toggles
used by both the sync and the document gate suites. `fixtures/fonts/` holds pinned Noto test
fonts (OFL); layout tests use `unit/transcript_document/_monospace_measurer.py` so they never depend on host fonts.
Red-checks of the layout, policy and write-back tests were done by mutation on a `git archive`
tree; the PDF tests need `pypdf` (`requirements-test.txt`).

## Playback format matrix (on-demand playback, v0.8.0)

`playback_matrix.py` is the one table of upload formats: each `Row` has the route the server must
pick (`direct`, `hls_video`, `hls_audio`), the expected codecs and, for HEVC, `chromium_demotes`
(the client `canPlayType` check sends Linux Chromium to a session). Files are re-encodes of the
committed speech clips, made with the **pinned** ffmpeg (`pinned_ffmpeg()`: `PLAYBACK_FFMPEG_DIR`, else the
host's pinned `/opt/ffmpeg-9.1`; never the distro's). Authoring needs the wide encoder set: the backend
image's 9.1 minimal build has only the app's 11 encoders and `generate_matrix` names what it lacks. WebM, HEVC
and Theora are committed (`media/README.md`). `python3 playback_matrix.py --list` prints the rows;
`--out DIR [--rows ...]` writes them. Consumers: `unit/tooling/test_playback_matrix.py` (rows re-probed),
`e2e/test_media_playback.py::TestFormatMatrix` and `scripts/bench/playback-load-test.py`.
