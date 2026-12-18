# backend/app/services/diarization — pluggable diarization providers

## Purpose

Speaker segmentation decoupled from ASR. Same skeleton as `../asr/` (`base.py` + `types.py` +
`factory.py` + one module per vendor) — read **`../asr/CLAUDE.md`** for the shared pattern and the
"register in the factory, never branch at a call site" rule. This file covers only what differs.

This package picks **where** diarization runs, per user (`transcription_diarization_source`).
When the answer is "this server", it runs in `ot-engine` (speakrs); there is no second local
engine to choose and no `diarizer_backend` setting (both were removed with the in-process
diarizer in v0.8.0).

## What a source MEANS is decided in one place: `services/pipeline_plan.py` (#1224)

`resolve_pipeline_plan` is the single decision point for "given this transcription engine
(local GPU / local CPU / cloud) and this stored source, which detector runs, where, on which
queue, and how its turns reach the text". Sources are `provider | local | pyannote |
asr_config | off` (`core/constants.VALID_DIARIZATION_SOURCES`, the only copy; the factory's
duplicate is gone). `asr_config` names another saved ASR configuration's speaker detection via
the `transcription_diarization_asr_config_uuid` user setting (locked with the source, #1109).
`load_plan_inputs` (`services/pipeline_plan_inputs.py`) gathers the inputs; the settings PUT and
`GET /user-settings/pipeline` already use it. **Never add a new `source == "..."` check at a
call site** — extend the resolver and its matrix test (`tests/unit/transcription/test_pipeline_plan.py`).

**The stages run what the plan says (#1225).** Dispatch resolves the plan once and carries
it in the stage context (`context["pipeline_plan"]`, read with `tasks/transcription/context.plan_of`);
no stage re-reads the stored source. What each execution means at run time:

| Execution | Who detects speakers, where |
|---|---|
| `inline_local` | this server's engine inside the GPU stage (`enable_diarization=True`) |
| `inline_asr` | the cloud transcription model returns them |
| `parallel_cloud` | pyannote.ai or another provider's speakers (`asr_config`) beside cloud transcription (`cloud_asr._run_parallel_cloud_asr_and_diarization`) |
| `post_stage_local` / `post_stage_cloud` | `rediarize_task` after the transcript is saved: local Whisper + pyannote.ai or `asr_config`, the tiny/base CPU path, and Automatic + a text-only timed cloud model |
| `none` | nobody (`off`) |

The post stage runs on the plan's queue (`cloud-asr` for a vendor, `gpu_preferred_queue()`
for this server's engine), merges per word or per segment (`merge`), then routes through
`finalize_segments` like every other path. A vendor failure there is NON-fatal: the
transcript stands without speakers and the post stage's task row records
`rediarize_task.CLOUD_DIARIZATION_FAILED_MESSAGE` (a fixed sentence, never vendor text).

**One merge (#1226).** Both cloud paths (the parallel path and the post stage) hand their
turns to `transcription/speaker_assigner.assign_speakers(frame, transcript, granularity=)`
with `diarize_segments_to_frame`; `granularity="segment"` gives each segment its dominant
speaker and its words follow. `utils/diarization_merge.merge_cloud_diarization` (word
midpoint, never labelled words) is deleted, gated by
`tests/unit/diarization/test_merge_unification_equivalence.py` (99.69% / 99.91% word agreement on the
real boundary fixtures; every disagreement a two-speaker word the overlap rule gets right
more often).

## Key files

- `asr_adapter.py` — **`ASRDiarizationAdapter` (#1226): another vendor's speech-to-text
  diarization, used only for its speakers.** pyannote.ai is the only hosted diarization-ONLY
  API in reach; every other vendor detects speakers only while transcribing, so this runs a
  saved ASR configuration with `enable_diarization=True` and keeps the
  turns. `speaker_turns` reads times and labels off the provider module's OWN parsed result
  (labels already through the shared `normalize_speaker_label`; never re-parse vendor JSON
  here): each timed word is a piece of its segment's speaker, same-speaker pieces closer than
  `COALESCE_GAP_S` (0.5 s) join, a segment with no timed words is one turn. **The text is
  discarded** (no field for it on `DiarizeResult`, logs carry counts only) and **billed**: the
  vendor charges a full transcription (the plan's `diarizer_double_billing` warning). A local
  or text-only provider is refused at construction. Every catalog model that returns speakers
  is driven through its real module in `tests/unit/asr/test_asr_diarization_adapter.py`.
- `errors.py` — fixed-sentence errors, the ONE definition of each: `DiarizerConfigUnusableError`
  (reason `pipeline_not_runnable`, permanent `CONFIGURATION_REQUIRED`; `factory` re-exports
  it), `DiarizationProviderFailedError` and its retryable `DiarizationRateLimitedError` (an
  `ASRRateLimitedError`). `str()` is never the vendor's text; the adapter logs that, sanitised.
- `factory.py` — `DiarizationProviderFactory.create_for_engine(engine, user_id, db,
  config_uuid=...)` turns the plan's engine (`pipeline_plan.post_stage_engine`: `local`,
  `pyannote_ai`, `asr_config`) into a provider; it never re-derives anything from a stored
  source (`create_for_source` / `create_for_user` are gone). `local` builds
  `LocalDiarizationProvider`; `pyannote_ai` raises **`DiarizationNotConfiguredError`** with no
  usable key (none stored, or one that no longer decrypts); **`asr_config`** builds an
  `ASRDiarizationAdapter` from the saved configuration through `get_diarizer_asr_config` (own
  or tenant-shared, `asr.user_providers` capability; the plan's `load_plan_inputs` uses the
  same lookup) and `ASRProviderFactory.create_from_db_config` (the one decryption path).
  Gone, unshared, local, text-only, untimed or undecryptable raises
  `DiarizerConfigUnusableError`, as does an engine no plan produces. The plan already folds
  "same provider and model as the transcription" into that provider's own speakers, so no
  second, billed call is ever built for it. Building makes no network call. The pyannote
  exception's text is
  the fixed sentence registered in `ErrorCategorizationService` as reason
  `diarization_not_configured` (permanent retry category `CONFIGURATION_REQUIRED`), so the file
  fails visibly instead of the pre-#1204 silent fallback that transcribed with diarization OFF.
- **The credential (issue #1204).** One `UserDiarizationSettings` row per user
  (`provider='pyannote'`, `name='pyannote.ai'`), written ONLY by
  `api/endpoints/diarization_settings.py` (`GET/PUT/DELETE /user-settings/diarization/pyannote`,
  `POST .../test`), gated by the `asr.user_providers` capability and refused (409) while the
  #1109 `transcription.diarization_source` lock is on. Encrypted with `encrypt_api_key`, read
  with `decrypt_api_key` (`get_pyannote_credential` / `has_pyannote_credential` here), and
  returned by no route. `PUT /user-settings/transcription` refuses switching TO `pyannote`
  without a key (409, `detail.code == "pyannote_key_missing"`, decided by the plan); deleting
  the key resets a `pyannote` source to the default. The
  connection test hits only the vendor's free `GET /v1/test`.
- `engine_provider.py` — this server's speaker detection: a diarization-only `jobs.diarize` job on
  `ot-engine` for a cloud or BYO transcript. The engine reads the original file by object key; the
  Python side merges the returned turns into the words and owns every database write. It is the
  only local detector; the factory refuses the run when the `external` family is switched off.
- `pyannote_provider.py` — pyannote.ai cloud diarization (`precision-3`; `precision-2` is retired and mapped to it). Distinct from
  `../asr/pyannote_provider.py`, which hits the *STT-orchestration* endpoint. Don't confuse them.
- **Provider ids say which engine RAN (#1229).** pyannote.ai reports `provider_name ==
  "pyannote.ai"` (`pipeline_plan.PYANNOTE_AI`); it used to say `pyannote`, the local in-process
  engine's id, so a cloud run was stored and displayed as the local engine. Rows written before
  v0.8.0 carry `native` (the retired v0.7.x sidecar) or `pyannote`; new local runs report the engine.
  These ids land in `media_file.diarization_provider` and in the per-file provenance
  (`services/file_provenance.py`), which maps each to where it ran.

## How it connects

- The user setting is `UserSetting["transcription_diarization_source"]`, written in
  `api/endpoints/user_settings.py` (validated by the pipeline plan) and read ONLY by
  `services/pipeline_plan_inputs.py`. Frontend: `components/settings/SpeakerDetectionSettings.svelte`.
- Two production call sites of `create_for_engine`, both inside a short read-only session (no
  HTTP inside it): `tasks/transcription/cloud_asr.py`'s parallel path (`parallel_cloud`) and
  `tasks/rediarize_task._build_detector` (the post stage, and a user's manual re-run, which
  plans with the file owner's CURRENT choice: `files/reprocess._dispatch_manual_rediarize`).
- `v434_reset_unusable_pyannote_source` rewrote `pyannote` to `provider` for users with no key
  and local transcription (the combination that used to be silently ignored and would now
  fail every file). A user WITH a key and local ASR now runs, and is billed for, pyannote.ai.
- Migration from the old boolean flag: `alembic/versions/v355_add_diarization_settings.py`.

## Gotchas

- **Label normalization and error sanitization are shared, not duplicated.** `base.py` delegates
  `_normalize_speaker_label` / `_sanitize_error` to the module-level `normalize_speaker_label` /
  `sanitize_provider_error` in `asr/base.py`. Change behavior *there* — both hierarchies use it, and
  `tests/unit/asr/test_speaker_label_normalization.py` asserts they agree. (Until #299 this proxied through
  `object.__new__(ASRProvider)`, which trips the ABC check and raised `TypeError` on **every** call,
  killing the label-normalization call in `pyannote_provider._parse_segments` and its twin in
  `local_provider.diarize`.)
- **Vendor-side failures of a configured key are still non-fatal**:
  `_run_parallel_cloud_asr_and_diarization` returns the speakerless ASR result when the
  pyannote.ai job itself fails. Only a *missing* key fails the file (#1204).
- `test_provider_sdk_compat.py` covers **no** module in this package. `asr_adapter.py`
  imports no SDK (the wrapped ASR module does, and that module is on the ASR list).
- **Deleting a saved ASR config resets every `asr_config` choice naming it** (plan E5):
  `DELETE /asr-settings/config/{uuid}` and `/all` remove the pointer for each holder (owner and
  share recipients) and revert a still-`asr_config` source to the default; the response's
  `diarizer_source_reverted` says whether the caller's was. Unsharing does not reset: the plan
  reports `diarizer_config_missing` instead.

## Transcript assembly in Python, and the engine job's settings

Moved here when the old top-level transcription package was dissolved (its modules went to the domain they
serve). `ot-engine` is the only model runtime; Python holds the engine job's configuration and
result handoff, the merge of speaker turns into text (the cloud-ASR route and speaker
re-detection; the engine assembles its own transcript), and the post-processing both routes share.

| Module | Role |
|---|---|
| `services/transcription/config.py` (`TranscriptionConfig`) | per-job settings both routes read; resolves the model name |
| `engine_client/config.py`, `job.py`, `audio_loader.py` | `EngineConfig` (the frozen job settings), `EngineResult` (engine result -> save stage handoff), `JobResult`, and the shared-volume WAV cleanup |
| `services/diarization/segment_dedup.py` | segment dedup and cleanup for transcripts assembled in Python |
| `services/diarization/speaker_assigner.py` | the one merge of speaker turns into words and segments (numpy; nearest-midpoint fill) |
| `services/diarization/boundary_resolver.py` | boundary smoothing of per-word speaker labels |
| `services/diarization/diarize_result.py` | the struct-of-arrays the assigner consumes |

### Whisper model selection

Default: `large-v3-turbo`. Resolution order is pinned value → `SystemSettings` `asr.local_model`
→ `WHISPER_MODEL` → the coded default (`TranscriptionConfig._resolve_model_name`).

| Model | Best for | VRAM | Translation |
|---|---|---|---|
| `large-v3-turbo` | English-optimized, speed-critical | ~6 GB | **NO** |
| `large-v3` | Non-English, translation, max accuracy | ~10 GB | Yes |
| `large-v2` | Legacy fallback | ~10 GB | Yes |
| `medium` / `small` | Low-VRAM, hybrid CPU leg | ~5 GB / ~2 GB | Yes |

Those figures and the `supports_translation` flags come from `ASR_PROVIDER_CATALOG` in
`services/asr/catalog.py` — the same catalog the settings UI reads. Keep them in sync there,
not here.

### Boundary correction (issue #193)

Two post-processing stages fix speaker mislabeling at turn boundaries. **Settings are DB-backed**
(super-admin UI, Settings -> Speaker Identification -> Speaker Engine, no restart); env
(`ENGINE_BOUNDARY_*`) is fallback-only.

- **Boundary smoothing** (default ON, pure CPU): collapses 1-3 word "wrong-speaker islands" flanked by
  the same speaker with no real pause. Runs at the `finalize_segments()` chokepoint in
  `app/services/diarization/segment_postprocess.py`, called from `app/tasks/transcription/finalize.py`. Code:
  `services/diarization/boundary_resolver.py` (`smooth_word_speakers`, `BoundarySmoothingConfig.from_db_env`). Key:
  `boundary_smoothing_enabled`.
- **Acoustic backchannel re-check** (default OFF, experimental): re-embeds short disputed/overlap words and
  reassigns by voiceprint cosine. The engine runs it in `ASSIGNED` mode (the decision is
  `engine/crates/ot-engine-assemble/src/recheck.rs`, the embedding pass `ot-engine-server/src/jobs/recheck.rs`);
  its keys ride on the job in `AssemblyOptions.boundary` (`boundary_acoustic_recheck_enabled`,
  `boundary_acoustic_cosine_margin`, `boundary_acoustic_max_word_dur`; a 0 margin or duration means the
  engine default). It needs the diarizer's speaker model and at least two speakers; without them it is
  skipped and the max-overlap labels stay.
- Settings API: `app/api/endpoints/engine_roles/engine_settings.py`. Metrics (WSER, islands, cpWER):
  `tests/fixtures/diarization_scoring.py`; DER lives in `backend/scripts/der_metric.py`. Benchmark:
  `backend/scripts/benchmark_boundary.py`. GPU-free regression:
  `backend/tests/integration/test_boundary_regression.py` (fixtures: `backend/tests/fixtures/boundary/`).

Docs: `docs-site/docs/features/boundary-correction.md`,
`docs-site/docs/developer-guide/diarization-boundary-correction.md`.

### Gotchas of the engine job

- Engine progress (`app/engine_client/progress.py`, `emit`) takes a `core/enums.TranscriptionStage`, the same value the client
  receives as `transcription_status.stage`; there is no separate engine stage vocabulary.
- `EngineConfig` is deliberately **DB-free**: settings are resolved and passed in, never read from the DB
  inside the engine. Keep it that way so it stays unit-testable.
- **⚠️ There is ONE stand-down checkpoint and it answers TWO triggers** (#809 + #823).
  `core/task_cancellation.stand_down_if_requested(where)` is what the boundaries in the engine
  tasks (`tasks/transcription/engine_task.py`) call. It consults, in this order:
  1. **A user cancel of THIS file** (#823) → `TranscriptionCancelledError` → the task layer's
     `tasks/transcription/cancellation.finish_cancelled` → file `CANCELLED`, message **acked**,
     **no requeue**. Signal: a Redis key `transcription_cancel:{task_id}` set by the API,
     read through a per-thread `ContextVar` scope each task binds around its body. Per-run, so
     cancelling one file cannot stand down a sibling running on the same `--pool=threads`
     worker; polled at most every `CANCEL_POLL_INTERVAL_S` (2 s) so a caller in a loop does not
     hit the broker on every pass.
  2. **Worker shutdown** (#809) → `TranscriptionAbortedError` → requeue, as below.

  Cancel is checked **first**: honouring the shutdown would requeue a job the user just
  stopped, and the next worker would only stand it down again. **Do not add a checkpoint to a
  stage whose task handles neither exception** — an abort through `except Exception` marks the
  file ERROR and acks (losing the work), and a cancel through it tells the user their file
  failed for a stop they asked for. `tests/unit/transcription/test_user_cancel_cooperative.py` is the gate
  on both.
- **A stopping worker stands down between stages, and the chain-level effect is not a failure**
  (#809). The checkpoint above raises `TranscriptionAbortedError`; the task layer
  (`tasks/transcription/context.requeue_after_abort`) turns the resulting
  `TranscriptionAbortedError` into `Reject(requeue=True)`. Two consequences worth knowing before
  you debug a "vanished" task: celery's tracer handles `Reject` in its own arm, so **`link_error`
  does NOT fire** — an aborted run is not marked ERROR and sends no failure notification — and
  the redelivered message **re-runs the task from the top**, resuming at the aborted stage's
  input rather than mid-stage. The preprocessed WAV is deliberately left on the shared volume on
  an abort so that redelivery need not re-download and re-decode.
