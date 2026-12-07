# app/transcription — CPU Whisper, speaker assignment and boundary smoothing

## Purpose

What Python still runs around the models. **`ot-engine` is the only model runtime** (transcription,
speaker detection, embeddings, clustering, redaction detectors; in every stack, no fallback). The
backend orchestrates: `app/engine_client/` talks to it and `app/tasks/transcription/` chains the
stages. This package holds the CPU Whisper path that has not moved yet (lane CPU-W), the merge of
speaker turns into text, and the post-processing both routes share.

| Module | Role |
|---|---|
| `transcriber.py` | CPU Whisper with faster-whisper's `BatchedInferencePipeline`; the decode loop calls the stand-down checkpoint |
| `audio.py` | audio loading for that path |
| `config.py` (`TranscriptionConfig`) | per-job settings both routes read; resolves the model name |
| `engine/` | `Engine.process` (the CPU Whisper job), `run_cpu_finalize` (dedup and speaker assignment of an `ot-engine` result), the job/result dataclasses and progress types |
| `speaker_assigner.py` | the one merge of speaker turns into words and segments (numpy; nearest-midpoint fill) |
| `boundary_resolver.py` | boundary smoothing of per-word speaker labels |
| `diarize_result.py` | the struct-of-arrays the assigner consumes |
| `crisperwhisper_normalize.py` | CrisperWhisper output to the standard word shape |

Speaker detection on this server is `services/diarization/engine_provider.py` over the engine
(`app/engine_client/health.py` answers whether it is reachable); read `app/services/diarization/CLAUDE.md`.
The pipeline plan (`services/pipeline_plan.py`) decides per user where speakers are detected (the ASR
provider, this server, pyannote.ai or off) and whether that runs inline in the engine job or as a post
stage after the transcript is saved.

## Whisper model selection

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

**Translation gotcha:** requesting "Translate to English" on a model that cannot translate does
**not** silently transcribe. `transcriber._resolve_task_and_language` consults
`ASRProviderFactory.get_model_capabilities`, logs `does not support translation — falling back
to transcribe`, and downgrades the task. Same safety net forces `language="en"` for
`english_only` models. The user still gets an untranslated transcript, so the UI guard matters —
the log line is the only signal at this layer.

## Boundary correction (issue #193)

Two post-processing stages fix speaker mislabeling at turn boundaries. **Settings are DB-backed**
(super-admin UI, Settings -> Speaker Identification -> Speaker Engine, no restart); env
(`ENGINE_BOUNDARY_*`) is fallback-only.

- **Boundary smoothing** (default ON, pure CPU): collapses 1-3 word "wrong-speaker islands" flanked by
  the same speaker with no real pause. Runs at the `finalize_segments()` chokepoint in
  `app/utils/segment_postprocess.py`, called from `app/tasks/transcription/finalize.py`. Code:
  `boundary_resolver.py` (`smooth_word_speakers`, `BoundarySmoothingConfig.from_db_env`). Key:
  `boundary_smoothing_enabled`.
- **Acoustic backchannel re-check** (default OFF, experimental): re-embeds short disputed/overlap words and
  reassigns by voiceprint cosine. The engine runs it; its keys ride on the job
  (`boundary_acoustic_recheck_enabled`, `boundary_acoustic_cosine_margin`, `boundary_acoustic_max_word_dur`).
- Settings API: `app/api/endpoints/engine_settings.py`. Metrics (WSER, islands, cpWER):
  `app/utils/diarization_metrics.py`; DER lives in `backend/scripts/der_metric.py`. Benchmark:
  `backend/scripts/benchmark_boundary.py`. GPU-free regression:
  `backend/tests/integration/test_boundary_regression.py` (fixtures: `backend/tests/fixtures/boundary/`).

Docs: `docs-site/docs/features/boundary-correction.md`,
`docs-site/docs/developer-guide/diarization-boundary-correction.md`.

## Gotchas

- Engine progress (`engine/progress.emit`) takes a `core/enums.TranscriptionStage`, the same value the client
  receives as `transcription_status.stage`; there is no separate engine stage vocabulary.
- `EngineConfig` is deliberately **DB-free**: settings are resolved and passed in, never read from the DB
  inside the engine. Keep it that way so it stays unit-testable.
- **⚠️ There is ONE stand-down checkpoint and it answers TWO triggers** (#809 + #823).
  `core/task_cancellation.stand_down_if_requested(where)` is what the boundaries in
  `engine/stages.py`, `transcriber.py`'s decode loop and the engine tasks (`tasks/transcription/engine_task.py`) call. It consults, in this order:
  1. **A user cancel of THIS file** (#823) → `TranscriptionCancelledError` → the task layer's
     `tasks/transcription/cancellation.finish_cancelled` → file `CANCELLED`, message **acked**,
     **no requeue**. Signal: a Redis key `transcription_cancel:{task_id}` set by the API,
     read through a per-thread `ContextVar` scope each task binds around its body. Per-run, so
     cancelling one file cannot stand down a sibling running on the same `--pool=threads`
     worker; polled at most every `CANCEL_POLL_INTERVAL_S` (2 s) so the decode loop does not
     hit the broker per segment.
  2. **Worker shutdown** (#809) → `TranscriptionAbortedError` → requeue, as below.

  Cancel is checked **first**: honouring the shutdown would requeue a job the user just
  stopped, and the next worker would only stand it down again. **Do not add a checkpoint to a
  stage whose task handles neither exception** — an abort through `except Exception` marks the
  file ERROR and acks (losing the work), and a cancel through it tells the user their file
  failed for a stop they asked for. `tests/unit/test_user_cancel_cooperative.py` is the gate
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
