# ASR: selection, failure, and per-vendor gotchas

## Selection & failure

- `create_for_user(user_id, db)`: `UserSetting["active_asr_config_id"]` → `UserASRSettings` row (own
  **or `is_shared`**) → `ASR_PROVIDER` env → `LocalASRProvider`. The "which row" half is
  `resolve_active_config(user_id, db) -> (provider, model, cfg | None)`: no provider built,
  nothing decrypted. `create_for_user`, `get_active_model_capabilities` and the pipeline plan's
  `load_plan_inputs` all resolve through it (they were three copies of the lookup). The env
  fallback's model per provider lives in one table, `_ENV_MODEL`, read by both `_from_env` and
  `resolve_active_config`. **Cloud ASR config is per-user**; the
  local model is admin-pinned globally via the `SystemSettings` key **`asr.local_model`**
  (`transcription/config.py:_resolve_model_name` — worker-pinned → DB → `WHISPER_MODEL` → `large-v3-turbo`).
- The pipeline plan's transcription step routes non-local providers to the **`cloud-asr`**
  queue (service `celery-cloud-asr-worker`, concurrency 16) so network-bound jobs never block the
  GPU; `tasks/transcription/dispatch.py:_plan_for_dispatch` resolves it once per run.
- **`UserASRSettings.is_active` is read (#1207).** `_active_config_row` treats an inactive row exactly like a
  dangling pointer (env / local fallback, a warning that says why), so `create_for_user`, `resolve_active_config`
  and the pipeline plan agree; `get_diarizer_asr_config` returns `None` for it too. `POST /set-active` refuses it
  (409 `asr_config_inactive`), a first config created inactive is not auto-activated, the promotion on deleting
  the active config skips inactive rows, and `/status` and the list do not present an inactive pointer as active.
  The pointer itself is kept, so switching the row back on resumes it.
- `resolve_config(cfg)` is the same env / local fallback for ANY row (or `None`): it lets
  `services/asr_switch_plan` plan a switch before making it. Every ASR-side switch
  (`set-active`, `clear-active`, first-config auto-activation, the promotion on delete)
  goes through `assess_asr_switch` and refuses (409 `{code, message}`) a diarization-step
  error the switch introduces (#1225), and ANY transcription-step error (#1228: on lite every
  switch onto local Whisper is `local_asr_unavailable`, whatever came before and whatever the
  #1109 lock says). Deleting the active config asks `active_delete_refusal` first (lite: 409
  when no remaining config can transcribe) and `choose_after_active_delete` after; the delete
  returns the switch shape (`config_uuid` + `pipeline_issues`, #1236). On lite a `local`
  config cannot be created or updated into, and the super-admin local-model endpoints 409.
- **A cloud plan never falls back to local Whisper (#1236).** `create_for_user` still degrades a
  config it cannot load to the env default or local (other callers rely on that), but the
  transcription stage (`tasks/transcription/core.py:_cloud_asr_provider_or_none`) refuses any
  provider other than the one the plan names: a construction error, a degrade to local, or a
  degrade to another vendor raises `CloudASRUnusableError`, whose text is
  `CLOUD_ASR_UNUSABLE_MESSAGE` (reason `pipeline_not_runnable`, permanent
  `CONFIGURATION_REQUIRED`); the raw cause goes to the ERROR log only. It used to transcribe on
  this server against the user's choice (full) or die inside the engine (lite). Errors from
  `transcribe()` propagate and the file is marked FAILED. Providers wrap failures in
  `RuntimeError`, which is **not** in the task's `autoretry_for=(ConnectionError, TimeoutError)`
  — a cloud ASR failure is not retried.

## Gotchas

- **Build providers from a saved config only via `ASRProviderFactory.create_from_db_config(cfg)`.**
  It is the one place that decrypts `api_key` *and* `access_key_id`; both `create_for_user` (job path)
  and the saved-config test-connection endpoint call it. Constructing `create_from_config(...)` directly
  from a row is how #300 happened — the job path dropped `access_key_id`, so AWS jobs silently ran under
  whatever boto3 resolved from `AWS_ACCESS_KEY_ID`/IAM while "Test connection" passed. Decryption
  failure raises `ValueError`; `create_for_user` catches it and degrades to env/local.
- Per-vendor: **aws** needs two creds and round-trips through the S3 bucket named by `AWS_TRANSCRIBE_BUCKET` (REQUIRED, no default since #1235: bucket names are global, so a guessable default could ship audio to another account; `transcribe()` and `validate_connection()` fail before any network call when it is unset; every S3 call carries `ExpectedBucketOwner`, STS account or `AWS_TRANSCRIBE_BUCKET_OWNER`; it is env, not DB, because it is deployment infrastructure and `user_asr_settings` has no column for it), wants
  BCP-47 (`en-US`) codes, and its custom vocabulary must pre-exist in AWS. **azure** needs a region, and
  diarization requires `ConversationTranscriber` — `SpeechRecognizer` silently returns no speakers.
  **google** takes a service-account JSON only (applied by mutating `GOOGLE_APPLICATION_CREDENTIALS`)
  and its `speaker_tag` is 1-indexed, converted *before* `_normalize_speaker_label`. **openai** has a
  hard 25 MB limit, speakers only from `gpt-4o-transcribe-diarize` (segment-timed
  `diarized_json`), and translation only on `whisper-1`. **assemblyai** must send
  `speech_models` (a list); UI model names are not API ids. **deepgram** v6 reads the whole file into
  memory and its `validate_connection` needs a management-scoped key. **speechmatics** uses the async
  `speechmatics-batch` client via `asyncio.run()` — the legacy `speechmatics-python` SDK silently drops
  speaker labels. **pyannote.ai**'s poll timeout is only **300 s** (vs 1800–7200 s elsewhere), so long
  files fail there first. **azure** and **google** `validate_connection()` make **no network call** — a
  bad credential still "validates".
- **`UserASRSettings.base_url` reaches the real request for `gladia` and `openai_compatible` only**
  (issues #594, #883). `create_from_config` forwards it to those two constructors; every other provider
  silently drops it. Both resolve it through `endpoint_guard.resolve_guarded_base_url`
  (`ASR_ALLOW_PRIVATE_ENDPOINTS`, a deliberately separate flag from `LLM_ALLOW_PRIVATE_ENDPOINTS`; it is an
  operator env var, never a per-user setting, so a user cannot grant themselves private-network egress). A
  refusal is `ASRConfigurationError` (names the flag, never the URL), propagated by `create_for_user`
  rather than degraded to local, for a private/loopback/link-local/docker-hostname target; metadata
  addresses stay refused even with the flag on. Gladia passes its vendor URL as the exempt `default`;
  `openai_compatible` passes `default=None` (every URL is checked). Only these two catalog entries say
  `supports_custom_url: True`.
- **`openai_compatible` (#883)** — `openai_compatible_provider.py`, any `POST /audio/transcriptions`
  server. Model name is free text (the catalog's single `custom` model is a sentinel); the API key is
  optional (placeholder sent); `base_url` is required by the schema (422) and may be the server root (a
  `/v1` is appended when the path is empty) or the full `/v1` URL. It is not env-selectable (no
  `ASR_PROVIDER` base-URL variable). It builds its own `httpx2` client with `follow_redirects=False`
  (the openai SDK's default client follows redirects, which would let a guarded public host redirect
  audio to an internal address) and `max_retries=0`. Asks for `verbose_json` plus word and segment
  granularities, retries once with `json` when the server rejects that (the result's `metadata` records
  the format and honest granularity). No client-side size cap; HTTP 413 gets a clear message.
  `supports_diarization` is False: speakers only appear if the server returns `speaker` on segments.
  The response parser is `_openai_response.py`, shared with `openai_provider.py`.
  **Accepted residual risk (DNS rebinding):** the guard resolves the host at construction and the HTTP
  client resolves again when it connects, so a hostile DNS server could answer differently the second
  time. Accepted, at parity with `llm_service`; per-request IP pinning is not implemented for this
  provider (Gladia pins where it matters). Revisit if this provider ever dials an unauthenticated
  multi-tenant resolver.
