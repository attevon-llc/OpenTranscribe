# Diarization: boundary correction, engine job gotchas, transcript assembly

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
