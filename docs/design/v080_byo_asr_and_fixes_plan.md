# v0.8.0 plan: #883 OpenAI-compatible BYO ASR provider, #1315 embedding repair offline fix

Status: plan only (2026-12-04). **[Cross-plan note 2026-12-04, optimization plan rev 2]** Cross-plan lane IDs: lanes A–D below are referred to as
**BYO-A..BYO-D** elsewhere; worktree `.claude/worktrees/byo-<a|b|c>`, branch `v080/byo-<a|b|c>-<slug>`. Lane D
(#1315) is **dropped from v0.8.0** (see its section). BYO-B and BYO-C merge **before** optimization lane L2-H, which
then owns the `services/asr/catalog.py` schema. Written for a fresh agent; load this file, then
`backend/app/services/asr/CLAUDE.md`, `backend/CLAUDE.md`, `backend/tests/CLAUDE.md`.
Standing rules that apply (user-level CLAUDE.md): provider plumbing stays in `services/asr/` behind
`ASRProvider`; thin handlers; timeouts and bounds on every outbound call; format/lint/mypy via
`scripts/safe-precommit.sh run --files <paths>` (never `--no-verify`); no dead code, no duplicate of
an existing helper. Lanes run unit tests only; the coordinator runs the one wave.

Docs relied on (read before coding, cite in PR):
- OpenAI audio transcription API: https://platform.openai.com/docs/api-reference/audio/createTranscription
  (`response_format` = json | text | srt | verbose_json | vtt | diarized_json; `timestamp_granularities[]`
  = word | segment, only valid with `verbose_json`; `language` ISO-639-1; 25 MB file cap on OpenAI itself).
- Speech-to-text guide: https://platform.openai.com/docs/guides/speech-to-text
- openai Python SDK (pinned `openai==3.55.1` in `backend/requirements.txt:317`, `-lite`, `-ci`; verify the
  exact `client.audio.transcriptions.create` signature against that pin, `openai.OpenAI(base_url=, api_key=,
  timeout=, max_retries=)`): https://github.com/openai/openai-python#readme. Use the SDK, no hand-rolled HTTP.
- HF Hub env vars: https://huggingface.co/docs/huggingface_hub/package_reference/environment_variables
  (`HF_HUB_OFFLINE`, `HF_HUB_CACHE`); cache probing: `huggingface_hub.try_to_load_from_cache` /
  `snapshot_download(local_files_only=True)` (https://huggingface.co/docs/huggingface_hub/guides/manage-cache).

---------------------------------------------------------------------------------------------------

## Issue #883: OpenAI-compatible BYO ASR provider

### Goal
A user (or admin) can add an ASR config of provider `openai_compatible` with a required `base_url`, an
optional API key, and a free-text model name, and transcribe end to end against any server speaking
`POST {base_url}/audio/transcriptions` (faster-whisper-server/speaches, LiteLLM, vLLM, LAN box, our
future Rust service). Acceptance criteria are the issue body's five items plus the triage corrections.

### Findings that shape the design (verified in the tree)
1. `OpenAIASRProvider` already exists (`services/asr/openai_provider.py`, 234 lines). Constructor
   `(api_key, model_name)`; no `base_url`. It hard-codes model-specific branches (whisper-1,
   gpt-4o-transcribe[-diarize]) and a 25 MB cap, and does NOT request word timestamps (segment-level only).
2. The SSRF guard exists but is private to Gladia: `GladiaProvider._resolve_base_url` (`gladia_provider.py:48`)
   calls `app.utils.url_validation.is_safe_url(url, allow_private=settings.ASR_ALLOW_PRIVATE_ENDPOINTS)`
   (`core/config.py:179`, `.env.example:753`) and raises `ASRConfigurationError` at construction. Gladia
   also re-checks poll URLs at `:172` and `:372`. `resolve_public_addresses` does real DNS resolution
   (the #820 dot-free-hostname gap is closed; keep a regression test, below).
3. Schema layer already validates scheme (`schemas/asr_settings.py:95`), persists `base_url`
   (`models/user_asr_settings.py:50`, String(500)), the API key is already stored encrypted
   (`decrypt_api_key` in `factory.py`), and the frontend already renders a base-url field when the catalog
   says `supports_custom_url` (`ASRConfigModal.svelte:442`, `asrSettings.ts:345`).
4. `--with-mock-asr` (mock Gladia stand-in at `http://mock-asr:5198`) is a private-range harness with the
   flag on; it speaks the Gladia protocol, not OpenAI. An OpenAI-shaped mock route is needed (lane C).
5. Enum/registries that must learn the new name: `schemas/asr_settings.py:26` (provider enum),
   `api/endpoints/asr_provider_catalog.py:35` (ordered list), `services/asr/catalog.py`
   (`ASR_PROVIDER_CATALOG`), `services/asr/factory.py` (`_KEY_REQUIRED`, `_ENV_MODEL`, `_from_env`,
   `create_from_config`, any `create_for_user` branch), `frontend/src/lib/api/asrSettings.ts:17,601`
   (provider union + display name), and generated OpenAPI/TS types (`backend/openapi.json`,
   `frontend/src/lib/api/generated/openapi.d.ts`). `test_pipeline_docs_tables.py` ties the catalog to docs
   tables, so the docs table must be regenerated.

### Owner questions (with recommendations)
Q1. Separate `openai_compatible` entry vs extend `openai`? Recommend SEPARATE (triage comment agrees): the
    field is required there and absent for `openai`; one name meaning both is how #594 happened. Do NOT leave
    `supports_custom_url` False on `openai`.
Q2. Subclass or share code with `OpenAIASRProvider`? Recommend one new module
    `openai_compatible_provider.py` with `OpenAICompatibleProvider`, and extract the response parser
    (segments/words/speaker mapping) from `openai_provider.py` into a shared `_openai_response.py` used by
    both, so there is a single parser. Do not copy the 25 MB/model branches: compatible servers have their
    own limits.
Q3. API key required? Recommend OPTIONAL (many self-hosted servers have none). Send a placeholder
    ("not-needed") to the SDK when blank, since the SDK refuses an empty key. `requires_api_key: False`
    in the catalog; the UI shows the key field as optional.
Q4. Default for `ASR_ALLOW_PRIVATE_ENDPOINTS` (false today). Recommend keep false; the whole point of this
    provider for self-hosters is LAN endpoints, so the admin sets the flag. Make the refusal message name the
    flag (as Gladia does). This is an operator env var (security posture), deliberately NOT a per-user
    SystemSettings value: a user must not be able to grant themselves private-network egress.
Q5. Audio egress notice. The provider sends the whole audio file to a user-chosen host. Recommend: same
    treatment as the other cloud providers (existing cloud-ASR consent / `asr_provider_policy_service`
    gating); the catalog `description` says "audio is sent to the endpoint you configure". Check how
    `tests/unit/test_asr_provider_policy_service.py` gates cloud providers and register the new name there
    (admin can disable user providers). Add the provider to `legal/documents/data-flows-annex.md` if cloud
    providers are listed there (rg first).
Q6. Large files. Compatible servers vary; OpenAI caps at 25 MB. Recommend a configurable per-config
    ceiling is out of scope; instead: no client-side cap for `openai_compatible`, a long bounded timeout
    (below), and a clear error on HTTP 413. Chunking is a follow-up, filed not built.
Q7. Diarization. Plain compatible servers return no speakers. `supports_diarization()` returns False so the
    existing diarization adapter (local sidecar) fills in speakers. **[Cross-plan note 2026-12-04, optimization plan rev 2]** The local sidecar is deleted in v0.8.0
    (optimization L3-D1/L3-E); BYO and cloud transcripts get speakers from **engine diarization** through
    `asr.family = external` (optimization plan §3.6, L2-F). If the server returns `speaker` on
    segments/words (our Rust extension, `diarized_json`-like) the parser maps them and `has_speakers=True`
    (see "Interfaces with the Rust pipeline"). Recommend a per-config capability toggle later; for 0.8.0 the
    response is the signal.

### Design
`services/asr/openai_compatible_provider.py`:
- `OpenAICompatibleProvider(api_key: str | None, model_name: str, base_url: str)`.
- `__init__` calls the shared guard (below) FIRST, before constructing any client: blank, scheme-less or
  malformed `base_url` raises `ASRConfigurationError` with no network call (AC 4). Normalise: strip, drop
  trailing "/", append "/v1" only if the path is empty (document: users give the root OR the `/v1` URL).
- Client: `openai.OpenAI(base_url=..., api_key=key or "not-needed", timeout=httpx.Timeout(connect=10,
  read=ASR_COMPAT_READ_TIMEOUT, write=300, pool=10), max_retries=0)`. Retries stay owned by the existing
  Celery/`ASRRateLimitedError` path (`errors.py`), not hidden in the SDK. Pass a custom `http_client` ONLY if
  needed to pin the validated IP (see DNS rebinding note); otherwise default.
- `transcribe()`: `client.audio.transcriptions.create(model=..., file=..., language=lang_or_omit,
  response_format="verbose_json", timestamp_granularities=["word","segment"])`. Fallback ladder on HTTP 400
  "unsupported response_format/timestamp_granularities" (servers differ): retry once with
  `response_format="json"` and record `timestamp_granularity="segment"/none` honestly in the result; log at
  INFO which rung was used. No other fallback.
- Parser: shared `_openai_response.py` builds `ASRSegment` (+ `ASRWord` list from `resp.words`, confidence
  from `avg_logprob` as today, `speaker` via `normalize_speaker_label`). Assign top-level `words` to
  segments by time overlap (verbose_json returns words as a flat list).
- Errors: map `openai.RateLimitError` -> `ASRRateLimitedError(provider="openai_compatible",
  retry_after=retry_after_of(exc))`; `openai.AuthenticationError`/`PermissionDeniedError` -> `RuntimeError`
  with sanitized message; connection errors -> message naming host only (never the full URL with query).
  Reuse `self._sanitize_error(str, key)` and `MessageFreeTracebackFilter` exactly as `openai_provider.py` does.
- `validate_connection()`: `client.models.list()` (many servers lack `/models`): on 404/405 report success
  with note "endpoint reachable, /models not implemented" rather than failing; must go through the guard.
- `supports_vocabulary()` False; `supports_translation()` False; `provider_name` "openai_compatible".

Shared SSRF guard (kills the duplicate): new `services/asr/endpoint_guard.py` with
`resolve_guarded_base_url(candidate: str, *, provider_label: str, default: str | None) -> str`,
extracted verbatim from `GladiaProvider._resolve_base_url` (default-exempt rule, `is_safe_url`,
`ASR_ALLOW_PRIVATE_ENDPOINTS`, generic `ASRConfigurationError` text, server-side log of the reason).
Gladia calls it with `default=DEFAULT_BASE_URL` (behaviour unchanged, its tests stay green); the compat
provider calls it with `default=None` (no exempt host: every URL is checked, including `https://api.openai.com`
which resolves public anyway). Keep Gladia's separate poll-URL checks as they are.
Security review points to cover in the PR (the issue demands a review of the guard):
- Guard runs at construction AND on the `/test-connection` path (it goes through `create_from_config`, so it
  is covered; add an explicit test).
- Redirects: set `follow_redirects=False` via an `httpx.Client` passed to the SDK (httpx default is already
  False; the openai SDK default client sets `follow_redirects=True`, verify against the pinned version and
  override). A guarded public host must not 302 into 169.254.169.254.
- DNS rebinding (resolve-then-connect TOCTOU): `is_safe_url` resolves once, the SDK resolves again.
  Mitigation: when `allow_private` is False, pass an httpx transport that re-validates the peer address, or
  document the residual risk as accepted and shared with the LLM path (decision for the reviewer; recommend
  accepting parity with `llm_service` and recording it in `services/asr/CLAUDE.md`).
- Metadata addresses stay refused even with the flag on (`url_validation.py` already does).
- Never log `base_url` with userinfo/query; strip credentials-in-URL at schema validation (reject
  `user:pass@`).
- The API key is stored encrypted (`UserASRSettings.api_key`), decrypted only in `create_for_user`, never
  returned (only `has_api_key`). Error messages pass through `_sanitize_error`.
- Egress: audio leaves the host; the consent/policy gate in Q5.

Settings placement (checked `core/constants.py` and `core/config.py`): connection settings are per-user DB rows
(`UserASRSettings`), no new SystemSettings. One new operator env var is justified: none needed for
timeout if we put a coded default in `core/constants.py` (e.g. `ASR_OPENAI_COMPATIBLE_READ_TIMEOUT_S = 1800`,
matching the 1800-7200 s used by other providers; check the neighbouring ASR constants and reuse one if it
exists). `ASR_ALLOW_PRIVATE_ENDPOINTS` already exists and is already in `.env.example`; update its comment to
mention the new provider. Run the `env-audit` coverage test (`test_env_coverage`-style) after.

### Exact files
Create:
- `backend/app/services/asr/openai_compatible_provider.py`
- `backend/app/services/asr/endpoint_guard.py`
- `backend/app/services/asr/_openai_response.py` (parser extracted from `openai_provider.py`)
- `backend/tests/unit/test_asr_endpoint_guard.py`, `backend/tests/unit/test_openai_compatible_provider.py`
Edit:
- `backend/app/services/asr/gladia_provider.py` (delegate `_resolve_base_url` to the guard; delete the body)
- `backend/app/services/asr/openai_provider.py` (use shared parser; behaviour unchanged)
- `backend/app/services/asr/factory.py` (register `openai_compatible` in `create_from_config` and the
  `create_for_user` path via `cfg.base_url`; NOT in `_KEY_REQUIRED` since key optional; NOT env-selectable via
  `ASR_PROVIDER` unless a base URL env exists: decide and say so in CLAUDE.md. Recommend not env-selectable.)
- `backend/app/services/asr/catalog.py` (new entry: `requires_api_key: False`, `supports_custom_url: True`,
  `requires_region: False`, `timestamp_granularity: "word"`, models: ONE sentinel `custom` entry meaning
  "user-supplied", `status: "experimental"`, `supports_diarization: False`)
- `backend/app/schemas/asr_settings.py` (enum; model validator: `base_url` REQUIRED and non-blank when
  provider is `openai_compatible`; reject userinfo in URL; model name required)
- `backend/app/api/endpoints/asr_provider_catalog.py:35` (list order)
- `backend/app/api/endpoints/asr_connection_tests.py` (forward base_url; already does at :99-138, confirm)
- `backend/app/services/asr/CLAUDE.md` (provider row; update the "`base_url` reaches the wire for gladia
  only" paragraph to "gladia and openai_compatible, via `endpoint_guard`"; fix catalog `supports_custom_url`
  comment at `catalog.py:347`)
- `.env.example` comment on `ASR_ALLOW_PRIVATE_ENDPOINTS`
- docs-site provider table (regenerate; see `test_pipeline_docs_tables.py` for the generator command)
- `backend/openapi.json` + `frontend/src/lib/api/generated/openapi.d.ts` (regenerate with the repo's
  generator script; do not hand-edit)
- mock harness: add `POST /v1/audio/transcriptions` (verbose_json with words) to the mock ASR server that
  backs `--with-mock-asr` (find with `rg -l "mock-asr|5198" scripts docker-compose*.yml`); test overlay doc
  `scripts/notes/test-overlays.md`.
Frontend:
- `frontend/src/lib/api/asrSettings.ts` (provider union at :17, display name at :601)
- `frontend/src/components/settings/ASRConfigModal.svelte`: make base URL REQUIRED (submit disabled when
  blank, mirroring `llmConfigForm.ts:95`), model field is free text when the catalog model list is the
  `custom` sentinel, API key marked optional; helper text about audio egress.
- i18n: new keys (provider label/description, "base URL required", "model name", "API key optional", egress
  note) added to ALL 12 locales in `frontend/src/lib/i18n/locales/{ar,de,en,es,fr,it,ja,ko,nl,pt,ru,zh}.json`
  (flat per-locale files); `npm run check:i18n` enforces parity only, translate for real. Frontend
  vitest additions beside `ASRConfigModal.create.test.ts`.

### Tests, red then green (unit lane, no stack)
1. Guard refusal (AC 3): `test_asr_endpoint_guard.py`: with `ASR_ALLOW_PRIVATE_ENDPOINTS=false`, each of
   `http://127.0.0.1:9000`, `http://10.0.0.5`, `http://192.168.1.2`, `http://169.254.169.254`,
   `http://localhost`, a dot-free hostname that resolves private (monkeypatch resolver), a hostname resolving to
   both public and private -> `ASRConfigurationError`. With the flag on: private allowed, metadata still
   refused. Watch these fail first by running before the factory/provider exist (ImportError is not a valid
   red: first write them against a stub that returns the URL unchecked, see red, then wire the guard).
2. Blank/malformed (AC 4): `""`, `"   "`, `"ftp://x"`, `"http://"`, `"http://u:p@host"` raise before any
   client construction (assert `openai.OpenAI` is never called, via monkeypatch spy).
3. Gladia regression: existing `test_gladia_provider.py` passes unchanged after delegating.
4. Provider behaviour with a fake `openai.OpenAI` (`httpx.MockTransport` through the SDK, not MagicMock, so
   real request shape is asserted): request hits `{base}/v1/audio/transcriptions`, multipart contains
   `response_format=verbose_json`, `timestamp_granularities[]=word` and `=segment`; response with words ->
   `ASRResult.segments[*].words` populated and aligned; response with `speaker` -> `has_speakers=True`;
   400 on verbose_json -> single retry with `json` and honest granularity; 429 -> `ASRRateLimitedError` with
   retry_after; 401 message contains no key; redirect to a metadata IP is NOT followed.
5. Schema: `openai_compatible` without `base_url` -> 422; with -> ok. Catalog test: entry has
   `supports_custom_url True`; `test_asr_catalog_*` and `test_pipeline_docs_tables.py` green.
6. Factory: `create_from_config("openai_compatible", ..., base_url=...)` returns the provider and forwards
   the URL; `test_asr_config_forwarding.py` extended. Existing `openai` branch still ignores `base_url`
   (explicit assertion so #594-style drift is caught).
7. Pending wave run (integration): `./opentr.sh start dev --with-mock-asr`, create a config pointing at
   `http://mock-asr:5198` with the flag on, upload a short file, assert transcript with word timings.
   Frontend: `npm run check`, vitest for the modal, `npm run check:i18n`, `npm run build`; open the page in a
   browser (DISPLAY=:11) and screenshot the form once at milestone end.

### Lanes
- A (sonnet, medium): `endpoint_guard.py` + Gladia delegation + guard tests (+ test 3). Smallest, lands first.
- B (sonnet, medium; after A): provider, shared parser, factory, schema, catalog, CLAUDE.md, tests 2,4,5,6.
- C (sonnet, low; parallel with B): frontend modal + 12 locales + generated types + docs table + mock-server route.
Merge A -> B -> C; one wave covers backend unit suite, `audit-tests.py`, schema/docs drift, frontend gate,
and the `--with-mock-asr` end-to-end run. Each lane ends with a worktree removal and a cleanup line.

### Standards addendum (**[Cross-plan note 2026-12-04, optimization plan rev 2]**)

| Standard | How it is checked |
|---|---|
| Python (ruff, mypy, bandit; split by concern; thin provider over the SDK) | `scripts/safe-precommit.sh run --files <paths>`; the wave runs both tiers `--all-files` |
| API: timeouts and bounds on every outbound call, SSRF guard, contract from code | `endpoint_guard.py` tests (redirects, rebinding); OpenAPI and frontend types regenerated in the schema commit (`api-types-current` hook) |
| Svelte, i18n, light/dark | `npm run check`, `npm run build`, vitest, `npm run check:i18n`; browser pass on `DISPLAY=:11` |
| Docker and shell (the mock-ASR route and its `--with-mock-asr` overlay) | shellcheck hook; `test_opentr_fresh_aux_isolation.py`; the mock image stays test-only |
| Tests that can fail | every test in "Tests, red then green" watched failing first; `python3 scripts/audit-tests.py backend/tests` |
| Lane identity | BYO-A/B/C: sonnet / medium (C: low); worktrees `.claude/worktrees/byo-<x>`, branches `v080/byo-<x>-<slug>` |

### Verification (wave)
`scripts/run-backend-tests.sh --throwaway-db backend/tests/unit/test_asr_*.py backend/tests/unit/test_openai_compatible_provider.py
backend/tests/unit/test_gladia_provider.py`, `python3 scripts/audit-tests.py backend/tests`,
`scripts/safe-precommit.sh run --all-files` (+ `--hook-stage pre-push`), mock-ASR end-to-end, a browser pass
of the settings modal in light and dark mode.

---------------------------------------------------------------------------------------------------

## Issue #1315: embedding_consistency_repair downloads the pyannote model at runtime

### Goal
When the in-process pyannote embedding weights are not in the local cache, the repair (and any other
`SpeakerEmbeddingService` user) fails CLEARLY and cheaply: no runtime Hub download attempt in offline or
air-gapped deployments, one INFO/WARNING line (not an ERROR traceback per batch), and the repair run still
finishes with an honest status.

### Root cause (verified)
- The log in the issue says "v3 repair failed for batch 0": mode `v3` = `pyannote/embedding` (512-d), which
  `SpeakerEmbeddingService._native_backend_usable` (`speaker_embedding_service.py:132`) excludes from the
  diar-native sidecar by design, so v3 can only run in-process. Detection is from OpenSearch
  (`EmbeddingModeService.detect_mode`); an install whose speakers index is v3 but whose model set (native
  default) lacks the pyannote weights hits this.
- `_initialize_model()` (`:218-271`) calls `Model.from_pretrained(self.model_name, token=hf_token)` with NO
  `local_files_only`, no `force_offline_if_requested()`, no timeout. It logs `logger.error` and re-raises.
  The sibling loaders (`speaker_attribute_service.py:80-84`, `opensearch_service/client.py:198`,
  `transcription/diarizer.py:89`, `chat/reranker.py:141`) already use the `utils/hf_hub_offline.py` pattern
  (`hf_offline_requested()` + `local_files_only=True`, `load_with_timeout`); this site was missed.
- `_run_repair_phase` (`embedding_consistency_repair.py:312-371`) catches `Exception`, `logger.exception`s
  and marks every file failed. Correct for real failures; wrong for "model deliberately absent".
- Other callers of `get_cached_embedding_service` (`combined_speaker_analysis_task`,
  `speaker_embedding_reassignment_task`, `embedding_migration_v4`) share the same defect. Fix at the service,
  not only in the repair task.

### Does #572 make it moot?
Partly, and not by 0.8.0 for certain. #572 (triage lines 110-119) removes the PyAnnote diarization path, but
the removal lists v4 (native ONNX, 256-d) as the replacement; the v3 512-d `pyannote/embedding` network has no
native equivalent (the code comment says so) and `embedding_migration_v4` (v3 -> v4 migration) still needs it
until every install is migrated. #572 retires the repair's pyannote branch only once (a) the v3 sunset
policy is decided (#659, owner question) or v3 installs are forced through migration, and (b) `pyannote.audio`
leaves the requirement files. #1315's own text says "retire with #572". So: ship the minimal fix now (it is
small and correct regardless), and add to #572's exit checklist: "delete the in-process embedding backend and
the v3 repair phase; the guard and test from #1315 are deleted with it". Recommend NOT building more than
the guard.

### Owner questions
Q1. When ONLINE and the weights are absent, should we download (current behaviour) or skip? Issue proposes
    skip; recommend: skip ONLY when `HF_HUB_OFFLINE=1` is requested; when online, allow the download but under
    `load_with_timeout` (consistent with other loaders; `.env.example` ships `HF_HUB_OFFLINE=0` so a bounded
    download is the norm). In both cases a missing/failed load is a typed, expected outcome, not an ERROR
    traceback per batch. If the owner wants strictly "no runtime download ever" for the repair task, pass
    `local_files_only=True` unconditionally for repair only (one-line variant, state in PR).
Q2. Run status for a skipped repair: recommend a distinct terminal `skipped_model_unavailable` reason in the
    run record so the admin UI shows "skipped: embedding model not installed", not "0 repaired, N failed".
    Check `embedding_consistency_run.py` / `test_embedding_consistency_failed_files.py` for the existing
    status vocabulary and extend minimally; if the UI has no slot, log INFO and mark files neither failed nor
    repaired (skipped).

### Design (minimal correct fix)
1. `utils/hf_hub_offline.py`: add `hf_model_cached(repo_id: str) -> bool` using
   `huggingface_hub.try_to_load_from_cache(repo_id, "config.yaml")` is repo-specific; prefer
   `snapshot_download(repo_id, local_files_only=True)` wrapped in `except LocalEntryNotFoundError` (documented
   public API; honours `HF_HUB_CACHE`). Return bool, never raises for absence.
2. `services/speaker_embedding_service.py`: new `EmbeddingModelUnavailableError(RuntimeError)` (module-level,
   exported). In `_initialize_model`: if `hf_offline_requested()` and not `hf_model_cached(model_name)`: raise it
   immediately with a message naming the model, the cache dir, and "pre-download or run the v4 migration"
   (no `Model.from_pretrained` call at all). Otherwise call `from_pretrained` inside `load_with_timeout`
   with `local_files_only=hf_offline_requested()` (pyannote 4 `Model.from_pretrained` forwards
   `local_files_only`; verify against the pinned fork `davidamacey/pyannote-audio@e3924b4`, else use
   `force_offline_if_requested()` as `diarizer.py` does). Re-raise `OSError`/hub `LocalEntryNotFoundError`
   from a failed load as `EmbeddingModelUnavailableError` (chain with `from`). Downgrade its log to
   `logger.warning`; keep `logger.error` for other exceptions. Do not catch broadly.
3. `tasks/embedding_consistency_repair.py::_run_repair_phase`: `except EmbeddingModelUnavailableError` BEFORE
   the generic handler: `logger.info("%s repair skipped for batch %d: %s", ...)`, mark files skipped per Q2,
   return 0. Optionally short-circuit at run start in `embedding_consistency_run.py` so a run for an
   unavailable mode does not fan out N batches that each re-probe (one probe, one INFO, run ends
   `skipped_model_unavailable`).
4. Other callers (`combined_speaker_analysis_task`, `speaker_embedding_reassignment_task`,
   `embedding_migration_v4`) already sit behind try/except or Celery retry; confirm each treats the new typed
   error as non-retryable (no retry storm). Add the exception to their non-retry sets only where a retry
   policy exists (`rg -n "autoretry_for|self.retry" ` in those files).

### Exact files
Edit: `backend/app/utils/hf_hub_offline.py`, `backend/app/services/speaker_embedding_service.py`,
`backend/app/tasks/embedding_consistency_repair.py`, (maybe) `backend/app/tasks/embedding_consistency_run.py`,
`backend/app/services/speaker_matching/CLAUDE.md` (one line under the `model_name`/`backend` note at :305).
Tests: extend `backend/tests/unit/test_hf_hub_offline.py`, `test_embedding_consistency_repair.py`,
`test_speaker_embedding_backend.py`. No frontend/i18n unless Q2 adds an admin-visible status string (then 12
locales).
Settings: none new; reuses `HF_HUB_OFFLINE` (env, already documented in `.env.example`, compose and
`docker-compose.offline.yml`).

### Tests, red then green
Run each against HEAD first and confirm failure:
1. `test_embedding_service_offline_missing_model_raises_typed_error`: monkeypatch `HF_HUB_OFFLINE=1`,
   `hf_model_cached` -> False, a `Model.from_pretrained` stub that fails the test if called; construct the
   service in `v3` mode with the native backend unusable. Today: `from_pretrained` IS called (stub trips) and a
   generic exception is raised -> red. After: `EmbeddingModelUnavailableError`, stub never called.
2. `test_load_passes_local_files_only_when_offline` (mirrors `test_speaker_attribute_service_offline_guard.py`):
   asserts kwarg threading; red today (kwarg absent).
3. `test_run_repair_phase_skips_on_model_unavailable`: `get_cached_embedding_service` raises the typed error;
   assert `logger.exception` NOT used (caplog: no ERROR record, one INFO), `on_file_fail` not called, returns 0,
   run is not stuck (completion accounting reaches the end). Red today: ERROR logged and files failed.
4. `test_hf_model_cached_false_for_empty_cache` using `tmp_path` as `HF_HUB_CACHE`; true after seeding a fake
   snapshot dir. Real library call, no mock of huggingface_hub internals.
5. Regression: a generic `RuntimeError` from the loader still logs ERROR and fails files (guards against
   over-broad catching).
Pending wave run: on the dev stack with `HF_HUB_OFFLINE=1` and an empty `pyannote/embedding` cache, trigger
`embedding_consistency_run` and confirm one INFO, run ends skipped; no network egress attempt (watch worker
logs; use `./opentr.sh logs celery-worker`).

### Lane
D (sonnet, medium): the whole fix, one concern per commit (helper; service; task). Light checks only.
**[Cross-plan note 2026-12-04, optimization plan rev 2]** **Dropped from v0.8.0.** The files it edits (`speaker_embedding_service.py`'s in-process backend,
`tasks/embedding_consistency_repair.py`) and the v3 path it fixes are deleted by optimization lanes L3-D1 and LE-E, so
#1315 is moot in v0.8.0 (optimization plan §10). If a v0.7.x patch release is cut, run this lane on `release/v0.7.0`
only.

---------------------------------------------------------------------------------------------------

## Interfaces with the Rust pipeline

Recommendation: YES, the v0.8.0 Rust GPU service should expose an OpenAI-compatible
`POST /v1/audio/transcriptions` and `GET /v1/models` in ADDITION to its internal protocol, as a documented
compatibility facade, and #883's provider is its first client.

Why:
- It gives the Rust service an independent, language-neutral contract that any client (and our own
  integration tests, and third-party tools like LiteLLM or the openai SDK) can use, and a place to test the
  Rust ASR stage in isolation from the Celery plumbing.
- It makes #883 immediately testable against a real server we control, instead of only a mock.
- It costs little: Rust web frameworks (axum + multipart) map directly onto the documented form fields.

Contract (subset to implement; cite the OpenAI reference above):
- Request: multipart `file`, `model`, optional `language`, `prompt` (ignored or mapped to hotwords),
  `response_format` in {`json`, `verbose_json`, `diarized_json`} (reject others with the OpenAI error shape),
  `timestamp_granularities[]` in {`word`,`segment`}, `temperature` (accepted, ignored).
- Response `verbose_json`: `{task, language, duration, text, segments:[{id,start,end,text,avg_logprob,...}],
  words:[{word,start,end}]}` exactly per the API reference so stock clients work.
- Extension (namespaced, additive, ignored by stock clients): `segments[].speaker` ("Speaker 1"... or
  `SPEAKER_00`, both accepted by `normalize_speaker_label`) and `words[].speaker`, plus
  `x_diarization: {engine, num_speakers}`. Prefer the shape OpenAI itself uses for `diarized_json`
  (`segments[].speaker`) so `OpenAIASRProvider`'s existing parsing already works and the extension is not
  bespoke; serve it when `response_format=diarized_json` OR `verbose_json` plus a request field
  `diarize=true` (extra multipart field, ignored by others).
- Errors: OpenAI error object `{error:{message,type,code}}`, HTTP 429 with `Retry-After` for backpressure so
  `retry_after_of()` -> `ASRRateLimitedError` works unchanged; 413 for oversize.
- Auth: optional bearer token (`Authorization: Bearer`), matching the provider's api_key field. **[Cross-plan note 2026-12-04, optimization plan rev 2]** The
  engine accepts its internal secret here (optimization lane L2-G implements this contract verbatim, with srt/vtt as
  extras, and consumes the golden fixture below).

How #883's provider consumes it: user adds `openai_compatible`, `base_url=http://<rust-svc>:PORT`, model
`whisper-large-v3` (or what `/v1/models` lists), key = ~~service token~~ **[Cross-plan note 2026-12-04, optimization plan rev 2]** the engine's deployment internal
secret, set by an admin (never a user `otst_` token: service tokens are verified only by Python, security plan §6.1;
optimization plan §4.1). Provider requests `verbose_json` +
word granularity; if speakers come back it sets `has_speakers=True` and the existing diarization adapter
(`tests/unit/test_asr_diarization_adapter.py`) skips local diarization for that file. Because the facade is
network-based, this also covers the gpu-split topology.

Cautions to hand to the Rust-pipeline planner:
- The facade must NOT become the main hot path. Internal Python <-> Rust traffic should keep its richer
  protocol (streaming progress, shared storage handles, no multipart re-upload). The OpenAI endpoint is a
  compatibility/test surface and the BYO path.
- Do not let the Rust service be the thing that justifies loosening the guard: the sidecar lives on a
  private network, so using it through #883 requires `ASR_ALLOW_PRIVATE_ENDPOINTS=true`. For the built-in
  Rust engine use the internal engine selection, not a BYO config.
- Keep the parser (`_openai_response.py`) the single place that interprets OpenAI-shaped responses so a
  contract test can feed the same golden `verbose_json` fixture to the Rust service's tests and the Python
  provider's tests (store the fixture under `backend/tests/fixtures/asr/openai_verbose_json_words.json`, add it
  in lane B, reuse from Rust).
- Timestamps: word times in seconds (float), 3 decimals, monotonic; segments cover words without overlap.
- Decision needed from owner: ship the facade in v0.8.0 or v0.9.0. Recommendation: spec now (this section),
  implement when the Rust ASR stage lands; #883 does not depend on it.

---------------------------------------------------------------------------------------------------

## Order and risk summary
1. ~~Lane D (#1315) is independent, small, ship first~~ **[Cross-plan note 2026-12-04, optimization plan rev 2]** Lane D is dropped from v0.8.0 (moot); v0.7.x patch
   only, on `release/v0.7.0`.
2. Lane A, then B and C (#883). Highest risk: SSRF review (redirects, rebinding) and SDK-version
   behaviour (`openai==3.55.1`); read the pinned SDK source for `timestamp_granularities` and
   `follow_redirects` before coding.
3. No overlap with the Rust hot-path lanes except `services/asr/CLAUDE.md` (docs) and the golden fixture.
   **[Cross-plan note 2026-12-04, optimization plan rev 2]** Also `services/asr/catalog.py` and the ASR settings UI, shared with optimization lanes L2-H/L2-I/L2-K/L2-L:
   BYO-B/C merge first (optimization plan §14.1).
