# ASR: local model catalog, licence profile, family routing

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
  `transcription.default_asr_family` on `/admin/transcription-defaults`, coded default `whisper` in
  `core/constants/asr.py` (one file model; `auto` and `parakeet` are opt-in);
  `_get_user_transcription_settings()["asr_family"]` is what the engine request builder reads. A
  deployment that locks model choice ignores a stored value.
- **Which Whisper size runs** (`engine_task.asr_models`): the per-file model, else
  `asr.local_model`, else `WHISPER_MODEL`. Family `whisper` sends it as `AsrOptions.model` and never
  reroutes (a model the engine does not serve fails the file). `auto` and `parakeet` send it as
  `AsrOptions.whisper_model` (feature `jobs.asr.whisper_model`): the engine runs it for every file it
  routes to Whisper and uses it for the language check, so the slot's model is not loaded for them.
- **Which model stays loaded** (`AsrOptions.deployment_choice`, feature `jobs.asr.deployment_choice`):
  a job with no per-file model runs the deployment's choice and says so (`request_builder`, only to an
  engine that advertises the feature); the engine then keeps the model its route settled on loaded when
  idle, one per family. A per-file model never sets it. Live tokens name the same choice (`wm`, and
  `pm` when the user's files run on Parakeet, `services/live/claims_policy.py`).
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
