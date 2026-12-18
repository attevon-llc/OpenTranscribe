# app/services/redaction — PII / profanity / toxicity moderation

## Purpose

Detect profane / offensive / toxic words and PII, then mask them at every display and export
surface with `[CATEGORY]` placeholders. **The full original transcript always stays in the DB**:
masking is a read-time transform over cached detection *spans*, never a rewrite. Per-user feature
(Settings → Content Redaction) with an admin enforcement floor (Settings → Redaction Policy) that
can force PII/toxicity/profanity and mandate censored exports. User docs:
`docs-site/docs/features/content-redaction.md`.

Detail lives in the notes directory `backend/app/services/redaction/notes/`: floor-audio-exports,
llm-egress, coverage-and-detectors, edit-redetection-and-snippets. Read the one for the area you touch.

## Key files

- `spans.py` — `RedactionSpan` + **`apply_redactions`, the one read-time masker** (pure, no I/O). `strict_word_offsets` is the reader for anything acting on audio and raises `StaleWordTimingsError` rather than guessing.
- `read_mask.py` — `mask_segment` / `is_segment_toxic`, pure read-time mask.
- `config.py` — `resolve_effective_config(db, user_id)` = user prefs ∪ admin `redaction.force_*` floor; `detection_config_for_all`, `detector_language_support`. Org floor (stored ∪ resolver, strictest wins, can only add): note floor-audio-exports.
- `service.py` — `RedactionService.detect_and_store` (detection, cached spans, `redetect_edited_segment`).
- `llm_guard.py` — **redact-before-LLM is centralized here**: every path shipping transcript text to a provider uses `resolve_llm_masking(db, media_file, egress=...)`; never call `resolve_effective_config` from a new LLM path. `egress_policy.py` holds `egress_style` and `for_remote_llm` (the remote-LLM PII floor).
- `coverage.py` — `uncovered_detectors`: which detectors a finished scan actually ran (`media_file.redaction_coverage`, v392).
- `export_policy.py` — who an export is masked for, whether it may be produced yet, the policy digest keying a cached render. Its docstring is the argument; read it before adding an export surface. `reveal_audit.py` audits reveals.
- `edit_guard.py`, `rescan_coordination.py` — segment-edit guard and the edit-to-rescan hand-off.
- `audio_mask.py`, `masked_media.py`, `masked_render.py` — audio masking (#1196).
- `summary_redaction.py` — AI summaries (#465), detects live; `detector_probe.py` — engine capability probe at startup.
- `detectors/` — `wordlist` (regex), `pii_engine` (`Text.DetectPii`), `toxicity` (`Text.Classify`), `llm`. The detectors run in the ENGINE through `app/engine_client/text.py`; this package only orchestrates.
- Worker `tasks/redaction/redaction_task.py` on the `redaction` queue → `celery-redaction` (the only `PRELOAD_REDACTION_MODELS=true`); settings API `api/endpoints/redaction/redaction_settings.py`; defaults `core/redaction_defaults.py`.

## Rules

- **Detect-once, cache-forever.** Spans cache on `transcript_segment.redactions` + `.toxicity`; enable, categories, style, custom words, allowlist, PII entities and toxicity threshold apply at *read* time. Only a segment text edit or a `REDACTION_MODEL_VERSION` bump re-detects. `detection_config_for_all()` deliberately ignores user/admin config. Overlaps merge, priority `pii > toxicity > profanity > custom`.
- NO `.env` vars for behavior: coded `DEFAULT_REDACTION_*`. Redaction is OPT-OUT (`DEFAULT_REDACTION_ENABLED = False`) and detection is gated on it; never-scanned files dispatch lazily on first read.
- **A detector reports THREE outcomes** (`DetectorUnavailableError`): found nothing (`[]`), ran and raised, could not run at all. Toxicity follows the same three, with a different disposition.
- Every export surface takes a **required** config and resolves the **requesting user's** policy; reveal via `?redact=false` is audited as `transcript.view_unredacted` through `reveal_audit.audit_unredacted_reveal`; **admin-forced categories never reveal**; `export_locked` removes every download reveal.
- `blur` emits HTML: originals are `html.escape`d but it must still pass the frontend `sanitizeHtml` allowlist. Plain-text surfaces mask `blur` as `label`.
- PII is not in `DEFAULT_REDACTION_CATEGORIES`; `ORGANIZATION` is excluded from default entities. Profanity and PII are English-only (other languages come back as `skipped_detectors`).
- A segment edit must not write a mask over the stored original (`edit_guard.py`); it sets `segment.words = None` before re-detection.

## ⚠️ Traps (each is an incident; full text in the notes)

- **`mask_segment` with no cached spans masks NOTHING** and returns the text unchanged. LLM tasks routinely reach a transcript whose spans are still NULL. `resolve_llm_masking` gates on `redaction_status == done` and raises `RedactionNotReadyError`; `defer_for_redaction` re-queues (bounded) instead of sending raw text. Chat masks inline instead (llm-egress note). Celery's `Retry` subclasses `Exception`: every deferring task must re-raise `Retry` before its broad `except`.
- **`done` says the scan FINISHED, not that it LOOKED.** `redaction_coverage` is the difference; both LLM egress paths (`llm_guard` and `chat/redactor`) check `uncovered_detectors`. NULL is trusted (pre-v392 rows); a language skip is not a gap; **a new detector needs a `REDACTION_MODEL_VERSION` bump**.
- **"Unavailable" and "failed" are one sink and two dispositions, do not collapse them.** Every masker reads `failures` (a dead detector withholds text); only `detect_and_store` reads `unavailable` and subtracts it before deciding FAILED, because FAILED is non-retryable in `llm_guard` and would break every LLM feature on a box without Presidio.
- **`transcript_builders.mask_segment_text` fails CLOSED** (`REDACTION_LLM_FAILSAFE_TEXT`), never the original; `build_speaker_segments` masks before truncating.
- **Toxicity emits a SCORE, never a span**: `_DETECTOR_CATEGORIES` maps `toxicity` to NOTHING on purpose; never route it into the blocking sink (it would refuse every LLM feature on a box without the weights).
- **Segment-edit re-detection is the one fail-closed path that WRITES**: a blocking failure sets the file `pending` (not `failed`, not a 4xx) and queues a full re-scan after ONE commit; the terminal write is conditional on `processing`. Pinned by `tests/redaction/test_segment_edit_redetection.py`, `test_segment_edit_request_path.py`, `test_rescan_coordination.py`.
- **Search snippets are a live-detection path** (`search/snippet_redaction`): call `detect_segment_spans` **ONCE PER SNIPPET**. Batching loses PII (`en_core_web_sm` reports each `PERSON` once per document: 31 of 32 snippets leaked). Same for `summary_redaction`: per leaf, never batched. Do not add a `redaction_status` gate there; its category gate is `enabled_categories`.
- **The `llm` detector is LOCAL-ONLY**: on a remote provider it makes no call and reports `llm` in `failures` (a gap, never a clean scan).
- **Remote-LLM PII floor** (`redaction.mask_pii_for_remote_llm`, default ON): for a REMOTE provider PII is masked whatever the owner chose; locality is `is_local_provider` and nothing else (fails closed). `ensure_prepared_for` raises a retryable error if text masked for a local model would reach a remote one.
- **No caller may hold a DB transaction across a detector call** (an engine call waits up to its deadline; issue #83). Batching is per TEXT, not per call.
- Any test claiming to prove a leak must use PII the detector actually detects (`555-1234` is not one).
- `_redacted_summary` (`api/endpoints/summaries/summarization.py`) serves both the summary read and its export from one masking call; `build_summary_export` must always be handed the already-masked dict.

## Checks

`tests/redaction/` (GPU-free), `tests/unit/redaction/test_remote_llm_masking_floor.py`, `test_chat_remote_llm_floor.py`, `test_llm_guard_egress_style.py`, `test_llm_redaction_detector_local_only.py`; `tests/integration/test_redaction_pipeline.py`; `tests/e2e/test_redaction_e2e.py`. ML detector tests are `@pytest.mark.models`.
