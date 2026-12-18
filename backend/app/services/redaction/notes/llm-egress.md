# Redaction: LLM egress, summaries, redact-before-LLM

## How it connects

- Worker `tasks/redaction_task.py` (`redaction.detect`, `redaction.reindex_all`) on the
  `redaction` queue → the `celery-redaction` container (the only `PRELOAD_REDACTION_MODELS=true`).
  One `reindex_all` run at a time: the admin trigger claims the `redaction_reindex_all` lease
  (`claim_reindex_run`) and passes its token to the task, which renews it while it dispatches;
  a second trigger gets `{"status": "already_running"}` and queues nothing.
- Read surfaces: `formatting_service::_apply_redaction`, `subtitle_service` (SRT/VTT/TXT),
  `utils/transcript_builders` (redact-before-LLM), `search/snippet_redaction` (search snippets
  — see the gotcha below), and `redaction/summary_redaction` (AI summaries, #465).
- **`summary_redaction` detects live and cannot use cached spans.** `redactions` is a column on
  `TranscriptSegment` holding offsets into *segment* text; a summary is different, LLM-authored
  text those offsets address nothing in. It is also **abstractive**, so it restates the
  transcript's PII in the model's own words — masking the transcript does not mask it. Subject is
  the **requesting user** (the read-surface rule from #85/`693a16c1`), not the owner. Structure-
  agnostic by design: `summary_data` is `extra="allow"` free-form JSON, so it walks the tree and
  masks every string leaf rather than naming `bluf`/`key_points`, which a custom prompt need not
  use. Top-level `metadata` is skipped — masking a `DATE_TIME` in `created_at` is a correctness
  loss and no privacy gain. ⚠️ **Per leaf, never batched** — same spaCy once-per-document
  property as snippets.
- **`_redacted_summary` (`api/endpoints/summarization.py`) now serves TWO routes off one
  masking call** (issue #885): `GET .../summary` (the read) and `GET .../summary/export` (the
  copy-button/download endpoint backing `SummaryModal.svelte`, rendered by
  `services/summary_export_service.build_summary_export`). #885 was filed as a redaction
  bypass on the export path and the premise was wrong — the export route calls the identical
  `_redacted_summary` helper, so there is exactly one summary-masking implementation, not two
  that could drift. `build_summary_export` itself never touches redaction; it must always be
  handed the already-masked dict.
- **Redact-before-LLM is centralized in `llm_guard.py`.** Every path that ships transcript text
  to a provider resolves its config through `resolve_llm_masking(db, media_file, egress=...)` —
  summarization, speaker identification and topic extraction (chat has its own, see below). Do not
  call `resolve_effective_config` directly from a new LLM path; see the gotcha below for why.
- **The remote-LLM PII floor (v0.10.0 decision D1).** SystemSettings `redaction.mask_pii_for_remote_llm`
  (coded default ON, `DEFAULT_REDACTION_MASK_PII_FOR_REMOTE_LLM`, admin Settings -> Redaction Policy, no
  env var) is carried on `EffectiveRedactionConfig.mask_pii_for_remote_llm`. For a REMOTE provider,
  `egress_policy.for_remote_llm` masks PII whatever the owner chose (`enabled`, `redact_before_llm`,
  `pii` category + detector, default entities, only ever added). A local model is untouched; locality is
  `is_local_provider` and nothing else (it fails closed, and it is never edited for a new provider).
  Batch: phase 1 calls `planned_llm_egress(db, user_id, task=)` with the SAME `LLMTask` phase 2 passes the factory (DB-only, same per-task resolution; `test_llm_factory_task_param_everywhere` pins each site's pair) and
  passes it as `egress`; phase 2 calls `ensure_prepared_for(egress, service.config, file_id=)` before
  sending, which raises a RETRYABLE `RedactionNotReadyError` when text masked for a local model (or none)
  would reach a remote one (connection switched mid-task, or a per-task resolver that disagrees). A
  never-scanned file defers and `defer_for_redaction` dispatches the scan, so a redaction-off user's first
  remote summary waits for a PII scan. Chat: `chat/masking._egress_kwargs` sends `remote_llm=True`, and
  `redactor._gather` floors the REQUESTER's policy before the per-file union (the recurrence leg too).
  No LLM at all (#403 D6) is not remote. Tests: `tests/unit/redaction/test_remote_llm_masking_floor.py`,
  `test_chat_remote_llm_floor.py`, `test_llm_guard_egress_style.py`.

- **⚠️ `mask_segment` with no cached spans masks NOTHING and returns the text unchanged.** This is
  the trap behind redact-before-LLM: `_dispatch_redaction` queues detection from the *same*
  post-processing step that queues summarization / speaker-ID / topic-extraction, onto a
  *different* queue. Nothing orders them, so the LLM tasks routinely reach a transcript whose
  `TranscriptSegment.redactions` are still NULL — the call looks masked and isn't.
  `resolve_llm_masking` is what closes this: it gates on `redaction_status == done` and raises
  `RedactionNotReadyError` otherwise, and `defer_for_redaction(self, exc)` re-queues the bound task
  (bounded by `REDACTION_LLM_MAX_DEFERRALS`) instead of sending raw text.
  Chat can't wait mid-request, so it masks inline instead (`services/chat/redactor.py`) — same
  guarantee, different tradeoff.
- **Celery's `Retry` subclasses `Exception`.** All three LLM tasks wrap their body in a broad
  `except Exception` that would swallow the deferral and report a failure, so each re-raises
  `Retry` first. Any new deferring task needs that arm too.
