# backend/app/services/asr — pluggable ASR providers

## Purpose

Eleven interchangeable speech-to-text backends behind one interface: `local` (GPU faster-whisper) plus
deepgram, assemblyai, openai, google, azure, aws, speechmatics, gladia, openai_compatible (BYO endpoint), pyannote.ai. The sibling `../diarization/`
uses the same skeleton but has its own traps — see `../diarization/CLAUDE.md`.

## Key files

- `base.py` — the `ASRProvider` ABC plus two **module-level** helpers every provider must use:
  `normalize_speaker_label` (maps `S1` / `A` / `"0"` / `spk_0` / `speaker_0` / `Guest-1` → `SPEAKER_XX`,
  each with a **different base index** — read its docstring before adding a format; the
  `SPEAKER_`-prefixed branch re-pads, so `SPEAKER_1` → `SPEAKER_01`) and `sanitize_provider_error`
  (scrubs keys before they reach logs or the UI). The `_normalize_speaker_label` / `_sanitize_error`
  methods are thin delegates, and `../diarization/base.py` delegates to the same two functions —
  they are module-level precisely so neither hierarchy needs an instance of the other's ABC (#299).
- `types.py` — normalized DTOs: `ASRConfig` in, `ASRResult`/`ASRSegment`/`ASRWord` out. Plain
  dataclasses, not Pydantic.
- `catalog.py` — `ASR_PROVIDER_CATALOG` (the admin UI's whole provider/model/price table,
  incl. per-model `supports_translation` and `status: tested|experimental`) + `_capabilities`.
- `factory.py` — `ASRProviderFactory` (resolution, construction, `get_model_capabilities` over the catalog).
  Every provider entry (and a model entry where it differs) also carries the capability
  the pipeline plan (`services/pipeline_plan.py`, #1224) is built on, each **pinned to the
  provider module's code, never to vendor docs**:
  - `timestamp_granularity` — `word` | `segment` | `none`.
    `tests/unit/asr/test_asr_catalog_timestamp_granularity.py` feeds each parser a fixture response
    and fails when the parsed result cannot honour the declared value. OpenAI is `none` at
    provider level (`gpt-4o-transcribe`/`-mini` are asked for `json`, which has no times) with
    `whisper-1` and `-diarize` overriding to `segment`; Azure is `segment` until a live
    response proves `NBest[0].Words` is filled (word times are never requested).
  `get_model_capabilities` returns it plus `supports_diarization` (model wins over provider,
  so OpenAI's `-diarize` model is the only OpenAI entry that returns speakers); that dict is what
  `/asr-settings/status.active_model_capabilities` carries (typed by `ASRModelCapabilities`). A
  new provider needs both fields, or `get_model_capabilities` fails closed to "no speakers, no
  timing" and the plan refuses speaker detection for it.
- `local_provider.py` — a **stub**: `transcribe()` raises `NotImplementedError`. Local transcription
  runs in `ot-engine` through `app/engine_client/`; this class exists for `validate_connection()` and so
  `provider_name == "local"` can be the routing signal.
- `model_discovery.py` — `served_local_models()` lists the catalog models the engine serves now
  (`services/local_models/engine_install.served_engine_ids`, the cached `loaded_models` of
  `AdminService.Capacity`). Nothing reads a Hugging Face cache: the engine installs and serves
  models only from its own models directory.
- `core/local_asr_catalog.py` (#1246, #366) is the ONE list of local ASR models, both families:
  13 Whisper (CTranslate2) ids and 2 Parakeet (`parakeet-tdt-0.6b-v3`, `-v2`, safetensors from the
  `avencera/*-cuda` repos scriptrs loads). Each entry carries repo, **pinned Hub revision**, a
  per-family file allow-list, size, VRAM hint, language set, tasks, timestamp grid, timing offset,
  licence facts and the engine's `engine_id`. Stdlib only. `local.models` in the provider catalog,
  `schemas/processing_request.VALID_LOCAL_ASR_MODELS`, the model library, the engine install and
  `scripts/ops/download-models.py` all read it (`test_catalog_drives_every_list.py`). Existing ids are
  stored in `asr.local_model` and `media_file.requested_whisper_model` and never change.
  The model library installs a model THROUGH THE ENGINE (`services/local_models/engine_install.py`:
  `AdminService.InstallModelSet` on the model's manifest set, `<engine id>-native` for a Whisper
  model, the engine id otherwise; the engine pulls with sha256, converts, exports and verifies).
  `/local-model/set` accepts only a catalog **Whisper** id (or an alias such as `crisperwhisper`)
  the engine serves now and whose licence, where the manifest pins one (D15, CrisperWhisper), is
  accepted: 400 `unknown_local_model` / 400 `local_model_not_pinnable` (Parakeet is served by the
  engine, not the Python worker) / 409 `local_model_not_installed`.
  A stored or env model name is read through `local_asr_catalog.served_model_id` (default model,
  per-file replay in `requested_options`, the engine job in `engine_task._job_inputs`, the
  `/local-model/active` card): an alias becomes its catalog id, and anything the engine does not
  serve (or not in the catalog) reads as `DEFAULT_MODEL_ID` (`large-v3-turbo`). `v496` rewrote the
  stored copies once and keeps its record in `system_settings` `asr.unserved_model_replacement`,
  which drives the model card's one-time notice (`services/local_models/model_replacement.py`).
- **Licence, recommendation and profile (L2-L).** Each entry also carries `commercial_use`,
  `licence_id`/`licence_url` and `recommended_for` (tasks `speed`, `multilingual`, `translation`,
  `light_gpu`, `cpu`; exactly one pick per task, never a restricted model: the dataclass refuses
  both at construction). `offered_models(profile)` is the one filter: only `engine_served` rows are
  offered at all (the other Whisper rows stay for the descriptors and for reading old stored
  values), then `self_hosted` offers every served row, `hosted` only commercially usable ones with
  word times. `require_offered` answers 400 `local_model_not_served` for an unserved row and 403
  `model_not_offered_in_profile` for a served one the profile hides; local ASR configurations go
  through `model_choice.require_offered_local_model`. The profile is
  `services/local_models/catalog_profile.py` (cloud edition = hosted; else `asr.model_catalog_profile`,
  default `self_hosted`, an unreadable value fails closed to hosted). Every surface that lists,
  downloads, selects or runs a model calls `offered_models`/`require_offered` (403
  `model_not_offered_in_profile`); `test_offered_models_call_sites.py` fails when one stops. A
  restricted model's download also needs `acknowledged_licence_id` (400 `licence_not_acknowledged`,
  `licence_acknowledgement.py`); a manifest-pinned licence needs the recorded acceptance
  (`licence_acceptance.require_accepted`, 409 `licence_not_accepted`). The docs licence table is
  generated (`scripts/build/generate-pipeline-docs.py`). Not done: the engine registry's own refusal
  under the hosted profile (`[catalog] profile` in the engine TOML).
- **The engine's descriptors are generated from the catalog**: `scripts/build/generate-engine-model-catalog.py
  --write` writes `engine/config/models.gen.json` (schema `ot-engine-models/v1`); the
  `engine-model-catalog-drift` hook runs `--check`, which also fails when a catalog `repo_id` or
  `revision` differs from the `engine/models/manifest.toml` set of the same `engine_id`, or when an
  entry with `engine_served=True` has no set. A change that makes the engine serve a model adds its
  manifest set and flips `engine_served`; hashes live in the manifest only.
- **Per-file model on the engine path** (`services/local_models/model_choice.py`,
  `require_servable_whisper_model`): where `engine_client.health.engine_backend_active()` says the
  engine serves transcription, any catalog id (alias resolved) the engine serves now is honoured;
  unknown is a 400 `unknown_local_model`, not served now a 409 `local_model_not_installed`. The Python path keeps its rule (pinned model or lightweight).
  `MediaFile.requested_local_model` is the alias of the `requested_whisper_model` column.
- **ASR engine preference** `asr_family` (`auto` | `parakeet` | `whisper`): user setting on
  `/user-settings/transcription` (reset group `engine`), admin default
  `transcription.default_asr_family` on `/admin/transcription-defaults`, coded default `auto` in
  `core/constants.py`; `_get_user_transcription_settings()["asr_family"]` is what the engine request
  builder reads. A deployment that locks model choice ignores a stored value.
- **Which family runs a file** is decided inside the engine job (`engine/crates/ot-engine-server/src/asr/family.rs`,
  table in its module docs): `auto` is sent to the engine as `ASR_FAMILY_AUTO` while both
  `parakeet` and `whisper` are enabled (else it is Whisper), Whisper identifies the language of the first speech, and
  Parakeet runs only for a language in its descriptor's set (v3: the 25 of its model card, v2: English). Anything else
  goes to Whisper with `Provenance.asr_routing_reason` (`user_choice`, `auto_speed`, `auto_task_translate`,
  `auto_language_not_supported`, `lid_unsupported_language`, `lid_low_confidence`, `lid_recheck`). A model named for
  one file is `on_unsupported = FAIL`: a language the model lacks fails the file instead of rerouting it. The reason is
  stored as `routing` on the transcription step of `processing_provenance` (closed set `ROUTING_REASONS`, free text is
  dropped) and shown in the file's Processing section. Row 11 of the table (a token-confidence safety net after
  decoding) is not built.

## Adding a provider

New `<vendor>_provider.py` subclassing `ASRProvider`, then three edits in `catalog.py` and `factory.py`:
an entry in `ASR_PROVIDER_CATALOG` in `catalog.py` (this alone drives the UI), an `if provider == "<name>"` branch in
**both** `_from_env()` and `create_from_config()` (`factory.py`), and the env-var name in `_KEY_REQUIRED` if it needs
a key. Finally add the module to `ASR_PROVIDER_MODULES` in `tests/unit/tooling/test_provider_sdk_compat.py` —
providers lazy-import their SDK *inside* methods, so that import smoke test is the only guard against
SDK drift. **There is no decorator/registry**; dispatch is a literal if/elif chain deliberately
confined to the factory. Call sites branch only on `provider_name != "local"`, never on a vendor name.

**Any provider that returns speakers can also be the speaker detector for another
transcription** (#1226): `services/diarization/asr_adapter.py` wraps a saved configuration and
keeps only its turns. Nothing in this package changes for it; a new provider becomes usable that
way as soon as its catalog entry says `supports_diarization` and its parser fills
`ASRSegment.speaker` (add it to `RUNNERS` in `tests/unit/asr/test_asr_diarization_adapter.py`).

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

## API keys

AES-256-GCM via `utils/encryption.encrypt_api_key` (HKDF-SHA256 key, `v4:` prefix; `v3:` PBKDF2 rows
and legacy Fernet auto-detected on read). Responses expose only `has_api_key` / `has_access_key_id`, never a value
or mask, on any route (the owner-only `GET /config/{uuid}/api-key` was removed in #1246).
Which cloud providers a plain user may pick, and whether they may save a key of their own, is
`services/asr_provider_policy.py` (`SystemSettings` `asr.cloud_providers_for_users`,
`asr.users_may_add_own_keys`; super_admin `GET/PUT /admin/asr-providers`). The pipeline plan
enforces it (`asr_provider_not_allowed`, `diarizer_provider_not_allowed`), so dispatch and every
ASR switch refuse without a check of their own; creating/re-pointing a config is checked in
`asr_settings.py` via `refuse_config_change`. Admins and the `ASR_PROVIDER` env default are exempt.
On PUT an empty/null `api_key` means **keep the existing key** (how the UI edits other fields);
changing `provider` **clears** it.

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
