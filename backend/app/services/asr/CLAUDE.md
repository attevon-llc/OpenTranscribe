# backend/app/services/asr — pluggable ASR providers

## Purpose

Eleven interchangeable speech-to-text backends behind one interface: `local` (this server's `ot-engine`) plus deepgram, assemblyai, openai, google, azure, aws, speechmatics, gladia, openai_compatible (BYO endpoint), pyannote.ai. The diarization providers use the same skeleton but have their own traps: `backend/app/services/diarization/CLAUDE.md`.

Detail lives in the notes directory `backend/app/services/asr/notes/`: local-models-and-family, selection-and-vendors.

## Key files

- `base.py` — the `ASRProvider` ABC plus two **module-level** helpers every provider must use: `normalize_speaker_label` (each input format has a **different base index**; read its docstring before adding one) and `sanitize_provider_error` (scrubs keys before logs or UI). The diarization `base.py` delegates to the same two functions (#299).
- `types.py` — normalized plain-dataclass DTOs: `ASRConfig` in, `ASRResult`/`ASRSegment`/`ASRWord` out.
- `catalog.py` — `ASR_PROVIDER_CATALOG`: the admin UI's whole provider/model/price table with per-model `supports_translation` and `status`.
- `factory.py` — `ASRProviderFactory` (resolution, construction, `get_model_capabilities`). Each provider/model carries `timestamp_granularity` (`word|segment|none`) and `supports_diarization`, **pinned to the provider module's code, never vendor docs** (`tests/unit/asr/test_asr_catalog_timestamp_granularity.py`). A new provider needs both fields or the plan fails closed to "no speakers, no timing".
- `local_provider.py` — a **stub** (`transcribe()` raises `NotImplementedError`): local transcription runs in `ot-engine` through `app/engine_client/`; `provider_name == "local"` is the routing signal.
- `model_discovery.py` — which catalog models the engine serves now; nothing reads a Hugging Face cache.
- `core/local_asr_catalog.py` — the ONE list of local ASR models (Whisper and Parakeet): pinned revisions, licence facts, `engine_id`. `offered_models(profile)` / `require_offered` are the one filter every list/download/select/run surface must call (`test_offered_models_call_sites.py`); a restricted model needs recorded licence acknowledgement. The engine's descriptors are generated from the catalog (`engine-model-catalog-drift` hook). Detail: note local-models-and-family.
- `endpoint_guard.py`, `asr_provider_policy.py`, `asr_switch_plan.py` — private-endpoint guard, which cloud providers users may pick, and switch assessment.

## Adding a provider

New `<vendor>_provider.py` subclassing `ASRProvider`, then: an entry in `ASR_PROVIDER_CATALOG` (this alone drives the UI), an `if provider == "<name>"` branch in **both** `_from_env()` and `create_from_config()` in `factory.py`, the env-var name in `_KEY_REQUIRED` if it needs a key, and the module in `ASR_PROVIDER_MODULES` in `tests/unit/tooling/test_provider_sdk_compat.py` (providers lazy-import their SDK inside methods, so that smoke test is the only guard against SDK drift). **There is no decorator/registry**: dispatch is an if/elif chain confined to the factory. Call sites branch only on `provider_name != "local"`, never on a vendor name. A provider that returns speakers can also be the speaker detector for another transcription (`services/diarization/asr_adapter.py`); add it to `RUNNERS` in `tests/unit/asr/test_asr_diarization_adapter.py`.

## Selection and failure

- `create_for_user`: `UserSetting["active_asr_config_id"]` → `UserASRSettings` row (own or shared, and `is_active`) → `ASR_PROVIDER` env → `LocalASRProvider`. `resolve_active_config` is the one lookup `create_for_user`, `get_active_model_capabilities` and the pipeline plan share. Cloud ASR config is per-user; the local model is admin-pinned via `SystemSettings` `asr.local_model`.
- The plan routes non-local providers to the `cloud-asr` queue so network-bound jobs never block the GPU.
- ⚠️ **A cloud plan never falls back to local Whisper (#1236):** the transcription stage refuses any provider other than the one the plan names (`CloudASRUnusableError`, permanent `CONFIGURATION_REQUIRED`; raw cause to the ERROR log only). Cloud ASR failures are not retried.
- Every ASR-side switch goes through `assess_asr_switch` and refuses (409) a diarization-step error it introduces and any transcription-step error; on lite a switch onto local Whisper is `local_asr_unavailable`.
- ⚠️ **Build providers from a saved config only via `ASRProviderFactory.create_from_db_config(cfg)`**: it is the one place that decrypts `api_key` and `access_key_id`. Calling `create_from_config(...)` from a row is how #300 happened (AWS jobs ran under ambient credentials while "Test connection" passed).

## API keys

AES-256-GCM via `utils/encryption.encrypt_api_key`. Responses expose only `has_api_key` / `has_access_key_id`, never a value or mask, on any route. On PUT an empty/null `api_key` keeps the existing key; changing `provider` clears it. Which cloud providers a plain user may pick or add keys for: `asr_provider_policy.py`, enforced by the pipeline plan (admins and the env default are exempt).

## ⚠️ Traps

- **`UserASRSettings.base_url` reaches the request for `gladia` and `openai_compatible` only**, resolved through `endpoint_guard.resolve_guarded_base_url` (`ASR_ALLOW_PRIVATE_ENDPOINTS`, an operator env var, never a per-user setting; metadata addresses stay refused). `openai_compatible` builds its own client with `follow_redirects=False`; DNS rebinding is accepted residual risk.
- **aws** `AWS_TRANSCRIBE_BUCKET` is REQUIRED with no default (#1235: a guessable bucket name could ship audio to another account); every S3 call carries `ExpectedBucketOwner`. **azure** diarization needs `ConversationTranscriber`. **openai** has a 25 MB limit and speakers only from the `-diarize` model. **pyannote.ai** polls only 300 s. **azure** and **google** `validate_connection()` make no network call. Other per-vendor traps: note selection-and-vendors.
- Local model ids stored in `asr.local_model` and `media_file.requested_whisper_model` never change; read them through `local_asr_catalog.served_model_id`.
- `asr_family` (`auto|parakeet|whisper`) is decided inside the engine job; a model named for one file is `on_unsupported = FAIL`.

## Checks

`tests/unit/tooling/test_provider_sdk_compat.py`, `test_asr_catalog_timestamp_granularity.py`, `test_catalog_drives_every_list.py`, `test_offered_models_call_sites.py`, `test_asr_diarization_adapter.py`.
