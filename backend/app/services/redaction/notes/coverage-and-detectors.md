# Redaction: scan coverage, detector outcomes, engine detectors

## Gotchas

- **⚠️ "Unavailable" and "failed" are one sink and two dispositions — do not collapse them.**
  `detect_segment_spans` takes `failures` (issue #324) and `unavailable`, a strict SUBSET of it.
  **Every masker reads only `failures`**, so a dead detector and a broken one both withhold text
  — correct, because both mean "could not look" and the next step is a provider. Only
  `detect_and_store` reads `unavailable`, and it **subtracts it before deciding FAILED**.
  That subtraction is load-bearing: `redaction_status = failed` is not an inert label, because
  `llm_guard.resolve_llm_masking` turns it into a **non-retryable** `RedactionNotReadyError`
  that `defer_for_redaction` re-raises at once. Marking every file FAILED on a deployment that
  simply has no Presidio would permanently break summarization, speaker-ID **and** topic
  extraction for every user with `redact_before_llm` on. Unavailable detectors go into
  `skipped_detectors` instead — which the frontend already toasts
  (`fileDetail/notificationHandler.ts`), so the operator sees it with no UI change. Re-running
  a scan does not install a dependency, so FAILED ("re-run me") is also just the wrong word.
- **⚠️ `done` says the scan FINISHED, not that it LOOKED — `redaction_coverage` is the
  difference.** Once unavailability became a skip (above), a scan could reach `done` having
  never run the PII detector. Every reader that trusted `done` alone then masked nothing,
  reported success, and sent the transcript on: `mask_segment` over an empty span list returns
  the input, with no error and no log line. The masker **cannot probe for itself** — "does
  the engine serve PII *now*" answers a different question from "did the detector that
  produced these spans run". Only
  the scan knows, and `skipped_detectors` is a **task return value** that reaches a Celery
  result backend with a TTL and a WebSocket toast — nothing a masker can read an hour later.
  So `detect_and_store` writes `media_file.redaction_coverage` (`v392`, `TEXT[]`) in the same
  commit as `done`, and `coverage.uncovered_detectors` is the one reader.
  - **`TEXT[]`, not JSONB.** One reader, by primary key, over a closed four-name vocabulary;
    nothing filters, aggregates or joins. JSONB buys nesting nobody needs and invites the
    column to become a second, undocumented status. No CHECK on the vocabulary either — a
    stray name grants no coverage (the gap is `required - covered`), and the hazardous state,
    a *missing* name, is what no CHECK can see.
  - **NULL is trusted, deliberately.** Pre-`v392` rows cannot be classified retroactively, and
    refusing them would break every existing file on upgrade day. `redaction.reindex_all` is
    the remedy and re-scanning writes the column. That residual is real; it is stated in
    `coverage.py` and pinned by a control test.
  - **A language skip is NOT a gap.** `detector_language_support` is subtracted first. Profanity
    and PII are English-only *by design*, identically on every future scan and unfixable by any
    operator action, so treating that as a gap would withhold every non-English transcript from
    every LLM feature permanently — a different decision from this one. An unavailable detector
    is the opposite on every count: a deployment fault, fixable by installing the dependency.
  - **A new detector needs a `REDACTION_MODEL_VERSION` bump.** Coverage records what ran, so a
    detector added to `DEFAULT_REDACTION_DETECTORS` reads as a gap on every previously scanned
    file until it is re-scanned. That was already true of the span cache; the column makes it
    enforced rather than tacit.
- **Both LLM egress paths are wired to coverage — `llm_guard` AND `chat/redactor`.**
  `_gather_chunk_segments` and `_gather_digest_plans` (`chat/redactor_{chunk,digest}_plans.py`, the gather
  halves of `mask_chunks`/`mask_digests`) each call `uncovered_detectors` beside their existing
  `redaction_status == done` check; a gap returns `None` (chunks) or skips the provenance read
  (digests), and both fall through to `_mask_inline`, which runs the detector here and now and
  fails closed. **The subject differs between them and that is deliberate**: `llm_guard` resolves
  the FILE OWNER's policy (the content is theirs), chat resolves owner ∪ requester per file
  (task #40, strictest-wins; see `chat/CLAUDE.md`). Pinned for chunks by
  `tests/unit/chat/test_chat_redactor.py::test_the_cached_path_refuses_a_scan_that_never_ran_pii`, and
  for digests by `tests/unit/chat/test_chat_redactor_fail_closed_branches.py`.
  ⚠️ That guard's predecessor was **unfalsifiable**: it used `555-1234`, which Presidio does not
  recognise as a phone number, so it passed whether the cached path or the inline path ran — it
  asserted the hazard with a string that could not demonstrate it either way. Any test here that

  truncating to 200 chars so the window can't slice a mask open.
- **Redaction is OPT-OUT (`DEFAULT_REDACTION_ENABLED = False`) and detection is gated on it.**
  `tasks/transcription/enrich.py::_dispatch_redaction` skips the scan when the owner has it
  off. Never-scanned files are dispatched lazily on first read, so an existing transcript with no
  spans is expected rather than a bug. (`redaction_task.py`'s docstring claimed the opposite until
  #296 — it now documents the gate.)
- **Enabling redaction withholds the transcript** until detection finishes:
  `crud.py::_redaction_pending` returns `redaction_pending: True` for `None|pending|processing`
  (`done`/`failed` never block). Usual cause of "my transcript is empty". The lazy scan is
  dispatched only for a file the pipeline has finished with (`COMPLETED`, or `ERROR` with an
  earlier transcript); a `PENDING`/`PROCESSING` file stays withheld without a scan, because the
  scan task's bookkeeping would take over its `active_task_id` and mark it completed.
- **⚠️ The detectors run in the ENGINE (v0.8.0, RF-R1); this package only orchestrates.**
  `pii_engine` and `toxicity` call `Text.DetectPii` / `Text.Classify` through
  `engine_client/text.py`; Presidio, spaCy, GLiNER and transformers are not imported by the
  backend. What that means here:
  - **Outcomes.** No engine registered, `AdminService.Capacity` unreachable, the role's feature not
    advertised, the model absent from `loaded_models`, or `UNKNOWN_FEATURE` / `MODEL_NOT_SERVED`
    at call time is `DetectorUnavailableError` (a skip); any other failed call is a failure.
    `pii_use_gliner` with no GLiNER model served is unavailable, **never** a patterns-only
    answer (it would read as a scan with the name model when it had none).
  - **Priority and deadline.** Request-thread callers (segment edit, chat in/out, snippets,
    summaries) default to `INTERACTIVE` with `REDACTION_ENGINE_TIMEOUT_INTERACTIVE_S`;
    `detect_and_store` sends `BULK` with `REDACTION_ENGINE_TIMEOUT_BULK_S`. A full class queue
    (`RESOURCE_EXHAUSTED`) is retried by gRPC's own retry policy (`engine_client.client._RETRY_CONFIG`).
    No caller may hold a DB transaction across a detector call (issue #83's split stands: an
    engine call waits up to its deadline).
  - **Batching is per TEXT, not per call.** The engine analyses each text of a call as its own
    document, so `detect_pii_batch` sending 64 chunks in one call keeps v0.7.0's results;
    joining texts into one string would not (the once-per-document `PERSON` gotcha below).
  - **Spans carry `revision`** (`ot_pii::PII_REVISION`) on PII spans; the field is omitted
    when unset, so other cached spans are unchanged. PII spans match v0.7.0's exactly
    (`tests/redaction/test_pii_engine_parity.py` replays the PII-300 rows), but GLiNER and toxicity
    scores match only within a tolerance, so `REDACTION_MODEL_VERSION` is `"v2"` (the evidence sits
    beside the constant) and every v0.7.0 scan is re-detected.
  - **History.** Until v0.8.0 the API process built Presidio (~10 s) and toxic-bert (~12 s)
    itself, behind a warm-up and build locks (issues #74, #1190), with `no_model_load` refusing
    builds on request threads and `redaction/device.py` moving models between GPU and CPU. All
    of that is gone; `detector_probe.py` is what remains of the warm-up.
- **The API process calls the detectors on FOUR live paths:** `chat/redactor._mask_inline`
  (reached *more* often since `v392`, because a scan that skipped `pii` falls through to it),
  `chat/output_redactor`, `redetect_edited_segment`, and `search/snippet_redaction`, the only
  one on an ordinary GET. `celery-redaction` is still the only `PRELOAD_REDACTION_MODELS=true`
  container; the variable now gates its start-up engine probe.

- **⚠️ The toxicity detector emits a SCORE, never a span — so `_DETECTOR_CATEGORIES` maps
  `toxicity` to NOTHING.** That entry is the one with a decision in it, and it is what makes
  reporting toxicity failures safe. Its outcomes used to be swallowed entirely
  (`detect_segment_spans` logged them at `logger.debug`; `score_texts` caught its own
  exceptions and returned `[None] * len(texts)`, the same value a transcript of blank segments
  produces), so a toxicity-only fault marked nothing, reported nothing, and left a column of
  NULL scores that read as "scored, not toxic". Both now follow the PII split — absent weights
  raise `DetectorUnavailableError` (reported, `done`, in `skipped_detectors` and out of
  `redaction_coverage`), a thrown inference is a hard failure (`failed`, worth re-running).
  **What they must NOT do is withhold text.** `toxicity` *is* a default category, so routing it
  into the blocking sink the obvious way would, on any box without the ~500 MB toxic-bert
  weights, mark every default-configured user's file stale on every segment edit, queue a full
  re-scan that ends in the same state, and refuse every LLM feature — for a detector whose
  absence cannot leave one character unmasked. `is_segment_toxic` is consumed only by
  `formatting_service` to flag a segment in the UI; the `toxicity` *category*'s maskable spans
  come from the `llm` detector, which keeps all four categories. Pinned by
  `tests/redaction/test_scan_coverage.py` (the storm control drives the real edit endpoint).

- **The `llm` detector is LOCAL-ONLY** (v0.10.0 §6.4): it sends unmasked text to find PII, so on a
  provider `is_local_provider` calls remote it makes no call, logs `llm_detector_skipped_remote`, counts
  `redaction_llm_detector_skipped_total{reason="remote_provider"}` and reports `llm` in `failures` (a
  coverage gap, never a clean scan). Pinned by `tests/unit/redaction/test_llm_redaction_detector_local_only.py`.
- PII is detected and cached but **not** in `DEFAULT_REDACTION_CATEGORIES` (too aggressive on
  conversation); `ORGANIZATION` is excluded from default entities (spaCy over-tags acronyms).
- Profanity and PII are **English-only** (`REDACTION_*_LANGUAGES`); unsupported languages come
  back as `skipped_detectors` rather than silently dropping.
- The `blur` style emits HTML; originals are `html.escape`d but it still must pass through the
  frontend `sanitizeHtml` allowlist.
