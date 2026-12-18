# backend/app/services/diarization — pluggable diarization providers

## Purpose

Speaker segmentation decoupled from ASR. Same skeleton as the ASR providers (`base.py` + `types.py` + `factory.py` + one module per vendor): read `backend/app/services/asr/CLAUDE.md` for the shared pattern and the "register in the factory, never branch at a call site" rule. This file covers only what differs.

This package picks **where** diarization runs, per user (`transcription_diarization_source`). "This server" runs in `ot-engine` (speakrs); there is no second local engine and no `diarizer_backend` setting.

Detail lives in the notes directory `backend/app/services/diarization/notes/`: plan-adapter-factory-credential, boundary-and-engine-job.

## ⚠️ What a source MEANS is decided in one place: `services/transcription/pipeline_plan.py` (#1224)

`resolve_pipeline_plan` is the single decision point for which detector runs, where, on which queue, and how its turns reach the text. Sources are `provider | local | pyannote | asr_config | off` (`core/constants.VALID_DIARIZATION_SOURCES`, the only copy). `services/transcription/pipeline_plan_inputs.py` gathers the inputs. **Never add a new `source == "..."` check at a call site**: extend the resolver and its matrix test (`tests/unit/transcription/test_pipeline_plan.py`).

- **The stages run what the plan says (#1225).** Dispatch resolves the plan once and carries it in the stage context (read with `tasks/transcription/context.plan_of`); no stage re-reads the stored source. Executions: `inline_local`, `inline_asr`, `parallel_cloud`, `post_stage_local` / `post_stage_cloud` (`tasks/diarization/rediarize_task.py`), `none` (table in the plan-adapter-factory-credential note).
- A vendor failure in the post stage is NON-fatal: the transcript stands without speakers and the task row records `rediarize_task.CLOUD_DIARIZATION_FAILED_MESSAGE` (a fixed sentence, never vendor text). Likewise `_run_parallel_cloud_asr_and_diarization` returns the speakerless ASR result when the pyannote.ai job fails; only a *missing* key fails the file (#1204).
- **One merge (#1226):** both cloud paths hand turns to `speaker_assigner.assign_speakers(frame, transcript, granularity=)` in this package. The old word-midpoint merge is deleted; do not reintroduce a second one (`tests/unit/diarization/test_merge_unification_equivalence.py`).

## Key files

- `asr_adapter.py` — `ASRDiarizationAdapter`: another vendor's STT diarization used only for its speakers. **The text is discarded and BILLED** (a full transcription). A local or text-only provider is refused at construction; never re-parse vendor JSON here.
- `errors.py` — the ONE definition of each fixed-sentence error (`DiarizerConfigUnusableError`, `DiarizationProviderFailedError`, retryable `DiarizationRateLimitedError`); `str()` is never the vendor's text.
- `factory.py` — `DiarizationProviderFactory.create_for_engine(engine, user_id, db, config_uuid=...)` turns the plan's engine (`local`, `pyannote_ai`, `asr_config`) into a provider and re-derives nothing from the stored source. `pyannote_ai` with no usable key raises `DiarizationNotConfiguredError` (permanent `CONFIGURATION_REQUIRED`), so the file fails visibly instead of the pre-#1204 silent fallback that transcribed with diarization OFF. Building makes no network call.
- `engine_provider.py` — this server's detector: a diarization-only `jobs.diarize` job on `ot-engine`; Python merges the turns and owns every database write.
- `pyannote_provider.py` — pyannote.ai cloud (`precision-3`); distinct from `backend/app/services/asr/pyannote_provider.py` (the STT-orchestration endpoint). Don't confuse them.
- Credential (#1204): one `UserDiarizationSettings` row per user, written ONLY by `api/endpoints/diarization/diarization_settings.py`, encrypted with `encrypt_api_key`, **returned by no route**; switching TO `pyannote` without a key is a 409 (`pyannote_key_missing`).
- `segment_postprocess.py`, `boundary_resolver.py`, `speaker_assigner.py`, `segment_dedup.py`, `diarize_result.py` — transcript assembly in Python (see the boundary note).
- **Provider ids say which engine RAN (#1229):** pyannote.ai reports `pyannote.ai` (`pipeline_plan.PYANNOTE_AI`); pre-v0.8.0 rows carry `native` or `pyannote`. They land in `media_file.diarization_provider` and the per-file provenance (`services/files/file_provenance.py`).

## Rules and traps

- **Label normalization and error sanitization are shared, not duplicated:** `base.py` delegates to `normalize_speaker_label` / `sanitize_provider_error` in `asr/base.py`. Change behavior there (`tests/unit/asr/test_speaker_label_normalization.py`).
- The user setting is read ONLY by `services/transcription/pipeline_plan_inputs.py`; written in `api/endpoints/accounts/user_settings.py`.
- Deleting a saved ASR config resets every `asr_config` choice naming it (plan E5); unsharing does not (the plan reports `diarizer_config_missing`).
- `test_provider_sdk_compat.py` covers no module here.
- Boundary correction (#193): settings are DB-backed (super-admin UI, no restart), `ENGINE_BOUNDARY_*` env is fallback-only; smoothing is default ON at the `finalize_segments()` chokepoint, the acoustic backchannel re-check is default OFF and runs in the engine. Docs: `docs-site/docs/features/boundary-correction.md`.
- Whisper model defaults and VRAM figures come from `ASR_PROVIDER_CATALOG` in `services/asr/catalog.py`; keep them in sync there, not here.
- `EngineConfig` is deliberately **DB-free** (settings resolved and passed in); keep it unit-testable. Engine progress takes a `core/enums.TranscriptionStage`.
- ⚠️ **ONE stand-down checkpoint answers TWO triggers** (`core/task_cancellation.stand_down_if_requested`): a user cancel of THIS file (checked FIRST; `TranscriptionCancelledError`, file `CANCELLED`, acked, no requeue, Redis key `transcription_cancel:{task_id}`) and a worker shutdown (`TranscriptionAbortedError`, requeue). **Do not add a checkpoint to a stage whose task handles neither exception** (an abort through `except Exception` marks the file ERROR and loses the work). Gate: `tests/unit/transcription/test_user_cancel_cooperative.py`.
- An aborted run is `Reject(requeue=True)`: `link_error` does NOT fire (no ERROR, no failure notification) and the message re-runs from the top; the preprocessed WAV is left on the shared volume on purpose.

## Checks

`tests/unit/transcription/test_pipeline_plan.py`, `test_pipeline_execution_matrix.py`, `test_asr_diarization_adapter.py`, `test_merge_unification_equivalence.py`, `test_speaker_label_normalization.py`; boundary regression `backend/tests/integration/test_boundary_regression.py`.
