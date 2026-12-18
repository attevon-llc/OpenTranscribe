# Diarization: execution table, adapter, factory, credential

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
