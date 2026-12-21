# app/services — business-logic layer

## Purpose

Everything between the API/Celery entry points and the data layer, as one subpackage per domain (`ls` this directory).
Endpoints and tasks stay thin and call in here. Long design text lives in the `notes/` folder of each domain named below.
`services/README.md` is an older tour that drifts: trust the code.

## Where things live

- **User-facing errors** — `services/transcription/error_categorization_service.py`. `UserErrorReason` is the only
  user-facing vocabulary (wire field `error_reason`), distinct from `app/utils/error_classification.py` `ErrorCategory`
  (retry policy, never on the wire). Every `user_message` is a FIXED sentence: the raw exception never reaches a client
  (#786). Classify ONCE at the failure site (`classify_failure(raw)`, #959), store `user_message` and `retry_category`, log
  the raw text at ERROR only; retry policy reads `stored_category(...)`, never `categorize_error` over stored prose.
  `scripts/guards/audit-error-disclosure.py` (pre-commit) fails an un-sanitized edge. All failure notifications go through
  `services/notifications/transcription_notifications.py::send_error_notification`.
- **Search / retrieval** — `search/` (chunks, hybrid/neural; **own CLAUDE.md** with the `cosinesimil` score trap),
  `opensearch_service/` (speaker/voiceprint kNN plane and file docs; `__init__` re-exports the old flat module's names),
  `backup/opensearch_snapshot.py`, `speakers/similarity_service.py`. The `transcript_summaries` index is retired (#67): a
  summary's source of truth is `media_file.summary_data`; the only code naming the retired index purges legacy documents
  (`privacy/opensearch_erasure.py`, `app/tasks/search/opensearch_integrity_task.py`). Since #963 a summary is also a derived
  `doc_type: "summary"` plane in `transcript_chunks`, never a second store of record.
- **Speakers** — `speakers/`, `speaker_matching/` (own CLAUDE.md), `clustering/` (own CLAUDE.md). **Anything that deletes a
  speaker or moves one out of a cluster or profile goes through `speakers/speaker_cleanup.py`.**
- **Privacy policy** — `privacy/` (#1280; own CLAUDE.md) is the ONE answer to "may voiceprints exist / may gender be inferred".
  Call `voiceprint_decision` / `gender_decision`; never re-read `speaker_attribute.*` or a user toggle; a speaker's tenant is
  its FILE's organization; every error path DENIES; switching a layer off HIDES, only `purge.py` deletes. Detail:
  `backend/app/services/privacy/notes/privacy-access-audit-holds.md`.
- **Collection visibility** — `media_collections/collection_visibility.py` answers "which collections may this caller see".
  Never add a raw `Collection` join beside it; a hidden collection answers exactly like a missing one (404 or empty page).
- **Content audit** — `audit/content_audit.py` is the ONE write path for content-access audit events
  (`record_content_event`); never call `audit_logger.log` directly for one. Governance events go through
  `stage_content_event` BEFORE the commit, then `audit_outbox.deliver_staged(db)` after it. Never put a name, title, text or
  reason in `details`. `audit/org_audit_view.py` resolves display names at read time, only inside the org.
- **Holds** — `holds/hold_guard.py` is the ONE answer to "is this file held". Never read `MediaFile.legal_hold` to decide to
  destroy or restart a clock (`test_hold_guard_single_source.py`). A hold freezes content: writes refuse via
  `api/hold_refusal.py`, tasks skip via `app/tasks/holds/hold_skip.py`; `tests/unit/holds/test_hold_freeze_coverage.py` classifies
  every write route and task.
- **File availability** — `files/file_availability.py` is the ONE read rule (trashed, or quarantined where the platform role did
  not reach). Never filter the flags by hand (`test_file_availability_single_source.py`); erasure and purge must NOT use it.
  Every event naming a file goes through `notifications/file_ws_event.send_ws_event_for_file`.
- **Takedown / quarantine** — `takedown/takedown_service.py` is where quarantine is SET; "platform wins". Notice records (#1254): `quarantine_file` needs `notice=` XOR `operator_action_reason=`.
  `takedown_removal.remove_file` ends an upheld takedown in deletion, chat content included (#1213). An automatic sweep, retry, re-drive or replay skips quarantined AND trashed files via `files/file_availability.available_pred`; a user or admin action that processes or replaces a quarantined file's content raises `takedown/takedown_processing_hold.refuse_if_under_takedown` (409, D-046) before it changes anything. Never the flag. Details: `docs/security/abuse-and-takedown.md`.
- **Providers** — `asr/` and `diarization/`: `base.py`, `types.py`, `factory.py`, one file per vendor. Add a provider by
  adding a module and registering it; never branch on provider name at a call site.
- **Deterministic ingest artifacts** — `ingest_artifacts/` (own CLAUDE.md): stats, extractive digest, keyphrases, no LLM and
  no OpenSearch (#403 D6). Digest sizing is from a MEASURED 128-wordpiece window.
- **Imported transcripts** — `transcript_import/` (own CLAUDE.md, #797): parsers, `submit.py`, `service.py`, `staging.py`.
  A file with `source_kind = 'import'` has NO media: every media surface refuses it (`app/core/media_origin.py`,
  `services/storage/errors.py`, `api/endpoints/files/media_less_guard.py`); a new media surface asks
  `has_media(file.source_kind)` first. `enrich_and_dispatch(media=False)` is the fan-out for such a file; the eval-corpus
  injector (`app/scripts/corpus_injection/`) writes through the same model.
- **Note templates (#562)** — a template IS a `SummaryPrompt`; one-summary-per-file 409: `summaries/note-templates.md`.
- **Redaction** (`redaction/`) and **watch sources** (`watch_sources/`) have their own CLAUDE.md.
- **Media in/out** — `media_sources/` (yt-dlp, provider registry), `storage/` (see `storage/storage.md`),
  `captions/subtitle_service.py`, `files/formatting_service.py`. **Every export surface takes a required redaction config**
  (#85, `transcript_document/CLAUDE.md`).
- **Transcript export** — `transcripts/transcript_export_service.build_export_content` (`txt json csv srt vtt md`), seam
  `transcripts/transcript_export_turns.py`; builders are pure functions of already-masked data; `md`/`json` carry the masked
  summary (503 on a masking outage, never summary-less). Layout and JSON v2: `transcripts/transcript-export.md`.
- **Word / PDF documents** — `transcript_document/` (own CLAUDE.md, #1278): async job, never the sync `GET .../export` (400 for
  docx/pdf). Share `redaction/export_policy.resolve_export_reveal` and `redaction/reveal_audit.py`; do not re-derive.
- **Captions** — `captions/` is the ONE cue segmenter (player track, downloads, bulk ZIP, burned-in video, SRT/VTT export
  agree). **Every plain-text surface masks `blur` as `label`** (`redaction/export_policy.plain_text_policy`): `blur`'s
  placeholder wraps the original word, which leaked in all six export formats.
- **Browser playback** — `playback/`: nothing is stored for non-browser-playable originals; `decision.py` picks
  `direct | hls_copy | hls_video | hls_audio` from the engine's probe (the backend runs no ffprobe); HLS sessions live on the
  engine (`app/engine_client/playback.py`); `api/endpoints/files/playback.py` proxies them behind an HMAC token with one
  uniform 404. `playback_path` is a third media object: purge, takedown and quarantine paths handle it.
- **No Hugging Face token.** Every model is ungated and the API downloads no model: the engine installs model sets
  (`local_models/engine_install.py`). The stored-token service and `/admin/hf-token` are gone; `v486` drops the old row.
- **Ops** — backup, cleanup, task detection/recovery (`jobs/`), usage, GDPR erasure (`privacy/gdpr_erasure_*.py`,
  `privacy/ledger*.py`; rules in `erasure_receipt/CLAUDE.md`).
- **Superseded task rows** — `jobs/task_row_supersede.py` (#1185) is the one definition of a superseded active row; see
  `app/tasks/CLAUDE.md`.
- **Identity / account security** — `auth/` (`idp_login_sync`, `idp_group_mapping_service`, `directory_sync_service`,
  `auth_mail_config_service`, `email_service`), `accounts/account_security_service.py`, `scim/`. Each rule has ONE
  implementation: **a second one is the failure mode they exist to prevent**. Credential or privilege changes go through
  `account_security_service` (policy, session revocation, audit). `super_admin` is refused before persisting and never
  demoted or touched by SCIM or directory sync; fail closed on ambiguity; disabling revokes. Methods live in `app/auth/`.
  Detail: `backend/app/services/auth/notes/identity-services.md`.

## Pipeline, provenance, settings

- **`transcription/pipeline_plan.py` is the one decision point (#1224):** a PURE function (no DB) choosing detector, execution,
  queue and merge for each cell of the engine, deployment and timing matrix. Lite never plans a local detector; no forced alignment (a
  `timing == "none"` model is refused for every detector); voiceprints are never taken from a vendor. Pinned by
  `tests/unit/transcription/test_pipeline_plan.py` and `test_pipeline_execution_matrix.py`. Do not re-open owner decisions.
- **Provenance (#1229): one writer, one reader.** Write ONLY via `files/file_provenance.record_stage(db, file_id, stage,
  **facts)` (one `jsonb_set` UPDATE, never read-modify-write; swallows its own DB error; refuses URLs and keys); read ONLY via
  `files/file_provenance_view.build_processing_steps`. `llm_facts` can resolve a hostname: call it outside a write session.
- **User transcription settings** are `UserSetting` rows (`schemas/transcription_settings.py`, `api/endpoints/accounts/user_settings_transcription.py`).
  Per-file overrides win for the Whisper model and "skip diarization" only; **language is NOT per file**.
  Detail: `backend/app/services/transcription/notes/pipeline-plan-and-provenance.md`.

## LLM features

Provider facts live only in the registry `app/core/llm_providers.py`; never branch on a provider name. Every feature names
its task (`create_from_settings(user_id, task=LLMTask.X)`; `test_llm_factory_task_param_everywhere.py`). Capabilities
(reasoning, context window) are MEASURED per model, never assumed from a name: `llm/llm-features.md`.
**Token limits (#790) are enforced at ONE seam: `LLMService.chat_completion` and `chat_completion_stream`**
(`llm/llm_budget.py`); never add a per-feature check, and a refusal (`LLMBudgetExceededError`) is never recorded as
success. Pricing is free only for an event recorded `local: true`. Detail: `backend/app/services/llm/notes/llm-token-budget.md`.
**Typed errors:** `MinIOService` raises `StorageError` / `StorageUnavailableError`, `LLMService` raises
`LLMUnavailableError` / `LLMResponseError`; narrow callers to these, never `Exception`.

## Media URL ingestion (yt-dlp)

`media_sources/media_download_service.py` (routing, import flow; yt-dlp in `media_download_ytdlp.py`, staging in
`media_download_staging.py`, providers via `protected_media_providers.registry`). Limits: **15 GB** and **4 h**. yt-dlp
failures return a fixed literal and log the real error (the raw message can carry cookie paths or the URL, #859).

## Exports and redaction

The three rules (#85) are in `transcript_document/CLAUDE.md` ("Exports and redaction").

## Gotchas

- Settings that look like env vars are frequently **DB-backed** (`SystemSettings` / `UserSetting`) with coded defaults in
  `app/core/constants/`. Check before adding an env var.
- GPU worker, CPU worker and `celery-redaction` load different models: importing a model-loading service into a task on the
  wrong queue pulls weights onto the wrong device.
- Speaker embeddings (two backends, one model, #571): `speaker_matching/CLAUDE.md`.
- Never hand-write a speaker delete/move/label path: see `speaker_matching/CLAUDE.md` (a label comes from a human or a
  voiceprint, never an LLM).

## Notes

`backend/app/services/privacy/notes/privacy-access-audit-holds.md`, `backend/app/services/auth/notes/identity-services.md`, `backend/app/services/files/notes/exports-captions-playback.md`,
`backend/app/services/transcription/notes/pipeline-plan-and-provenance.md`, `backend/app/services/llm/notes/llm-token-budget.md`. Docs: `docs-site/docs/features/llm-integration.md`,
`docs-site/docs/features/transcription.md`, `docs-site/docs/configuration/neural-search-setup.md`.
