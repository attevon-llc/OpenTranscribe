# Pipeline composition, per-file provenance, user transcription settings

Moved from `services/CLAUDE.md`; every rule still applies.

## User transcription settings

Per-user prefs (Settings → Transcription and Settings → Speaker Identification; one endpoint, saved per tab group) are `UserSetting` key/value rows shaped by
`schemas/transcription_settings.py` and served from `api/endpoints/accounts/user_settings_transcription.py`
(`GET/PUT /user-settings/transcription`): source language + translate-to-English, LLM output
language,
garbage-segment cleanup + threshold, VAD tuning; recording/audio-extraction live on sibling
routes. **Per-file overrides win, for these only**: the Whisper model (the deployment's model or tiny/base; anything else is a
422), and "skip diarization". They are stored on the `media_file.requested_*` columns when a
file is dispatched, and a retry/recovery replays them (`reuse_requested_options`,
`tasks/transcription/requested_options.py`). **Language is NOT per file**:
`dispatch_transcription_pipeline` still accepts `source_language`/`translate_to_english`, but no
endpoint sets them, so language and translation always come from the user's prefs. Adding them
to the upload/reprocess requests is a separate decision.

## Pipeline composition: `services/transcription/pipeline_plan.py` is the one decision point (#1224)

Transcription and speaker detection are chosen independently, each local or cloud.
`pipeline_plan.resolve_pipeline_plan(PlanInputs) -> PipelinePlan` is a **pure** function
(constants only, no DB) that decides, for every combination of transcription engine
(`local_gpu`, this server's engine on its GPU or CPU threads, / `cloud`), stored speaker-detection source, deployment (full /
lite) and the model's timestamp granularity: which detector runs (`asr` / `local` /
`pyannote_ai` / `asr_config` / `off`), how (`inline_asr`, `inline_local`, `parallel_cloud`,
`post_stage_local`, `post_stage_cloud`), where, on which queue, how turns are merged
(`word` / `segment`), and the voiceprint step (always this server: `inline_native` after the
local engine, otherwise `embedding_stage` on `cpu`). Problems are `PlanIssue`s with a stable
`code` (also the i18n suffix `settings.pipeline.issue.<code>`) and a fixed sentence in
`ISSUE_MESSAGES`; only `severity == "error"` blocks. `pipeline_plan_inputs.load_plan_inputs`
gathers the inputs (active ASR via `ASRProviderFactory.resolve_active_config`, the #1109 lock,
the pyannote.ai key, the catalog capabilities); `plan_for_user` composes the two.

Owner decisions it encodes (do not re-open): lite has no local transcription and no local
speaker detection; Automatic with a text-only model detects speakers on this server (full only);
**no forced alignment / wav2vec2** — a model with `timing == "none"` is refused for every speaker
detector (`asr_no_timing_for_speakers`); voiceprints are never taken from a vendor. Every cell is
pinned by `tests/unit/transcription/test_pipeline_plan.py` (full and lite tables). On lite a local
detector is never planned to run: the cell keeps `engine: local` and its blocking issue but
plans `execution: none` (no queue, no voiceprint step), and "this server" is refused even when
transcription is local too (#1228). Consumers: the settings
PUT (409 on a NEW selection with a diarization-step error), the ASR-side switches
(`services/asr_switch_plan`: diarization-step errors the switch introduces, and every
transcription-step error), `GET /user-settings/pipeline`, and every pipeline
stage (#1225: dispatch resolves it once and carries it in the chain context; what each cell
then does is pinned by `tests/unit/transcription/test_pipeline_execution_matrix.py`).

## Per-file processing provenance (#1229): one writer, one reader

`media_file.processing_provenance` (JSONB, `v437`, `{"v": 1, "steps": {<step>: {...}}}`, shape
in `schemas/processing_provenance.py`) records, per step, which provider/model completed it and
where it ran. Steps: `transcription`, `diarization`, `voiceprints`, `summary`, `topics`,
`speaker_names`.

- **Write ONLY through `file_provenance.record_stage(db, file_id, stage, **facts)`.** It is one
  `UPDATE ... jsonb_set` statement (never read-modify-write: the LLM tasks finish concurrently
  for one file; `tests/unit/files/test_file_provenance_record.py` holds a row lock to prove it) inside
  a savepoint, and it logs and swallows a DB error so provenance can never fail the stage write
  it rides in. Unknown fact names raise `TypeError` (`base_url`, `api_key` are refused by
  construction); a URL-shaped value is dropped. `new_run=True` (the transcript save) starts a
  fresh document, so an earlier run's voiceprints/summary never describe a new transcript.
- The `*_facts` helpers (`transcription_facts`, `diarization_facts`, `voiceprint_facts`,
  `llm_facts`, `inline_speakers_by`) turn what a stage knows into canonical facts so call sites
  stay one line. `llm_facts` calls `llm_guard.is_local_provider`, which can resolve a hostname:
  call it in the no-session phase, never inside a write session.
- Speaker-detection ids are canonical: `native` / `pyannote` = the local engines (server),
  `pyannote.ai` = the cloud service, a transcription vendor id = that vendor's own speakers.
  A legacy `pyannote` cannot be told apart from pyannote.ai, so the reader gives it no location.
- **Read ONLY through `file_provenance_view.build_processing_steps(media_file)`**, served as
  `processing_steps` on `MediaFileDetail` and `GET /my-files/{uuid}/status`. Display names are
  proper nouns, pre-formatted here. `NULL` = processed before recording began: rows are
  composed from the older columns with `recorded="legacy"` and anything they cannot say is
  `not_recorded`; a document with a `transcription` entry means a missing step is `not_run`.
- The scalar columns (`asr_provider`, `diarization_provider`, ...) stay the queryable index and
  are still written where they were; `record_diarization` updates them for a post stage.
