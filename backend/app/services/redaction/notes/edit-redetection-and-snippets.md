# Redaction: segment-edit re-detection and search snippets

- **⚠️ Segment-edit re-detection is the one fail-closed path that WRITES** — and it runs on a
  request thread, so it is where an engine outage is most likely to meet a user. `crud.py`'s `text_changed` branch used to persist whatever
  `detect_segment_spans` returned; since that call swallows a detector exception, an outage was
  cached as `redactions = NULL` under `redaction_status = done`, and **every later read then
  took the cached-span path and found nothing to mask**. Unlike the request-scoped fixes in
  `chat/redactor.py`, the leak outlived its cause — the detector never had to fail again.
  `RedactionService.redetect_edited_segment` now owns the decision: it keeps the spans the
  detectors that DID run found (real findings, and detected against the NEW text so their
  offsets address the text they are stored beside — the previous spans are simply dropped,
  because nothing can realign them to edited text), and on a **blocking** failure sets the file
  to `pending` + queues `redaction_detect_task`.
  `pending`, not a new sentinel: every status-aware reader already honours it (`_redaction_pending`
  withholds, `chat/redactor_chunk_plans._gather_chunk_segments` refuses non-`done` and falls
  through to inline fail-closed masking, `llm_guard` defers **retryably**). Not `failed` — that is non-retryable in
  `llm_guard`. Not a 4xx — a detector outage must not block a user fixing a typo.
  **The edit commits ONCE and queues after it.** The stale mark joins the edit's own
  transaction (no reader ever sees the new text beside `done`), and the full re-scan is published
  only after that commit, with a `countdown` (`REDACTION_EDIT_RESCAN_DELAY_SECONDS`). The status
  is the debounce claim: an edit on a file already `pending` or `processing` rides the scan that
  is coming, so an edit-and-undo pair or a run of corrections costs one scan, not one each
  (LOADRUN3: 114 of 114 edits each queued a full scan, two commits per PUT, the publish between
  them). Re-detecting only the edited segment was rejected: `redaction_status` is per FILE, so a
  segment-scoped scan could not tell readers when every edited segment was covered without a new
  per-segment marker (a schema change); the full re-scan is the one path that ends in `done`.
  **Every interleaving is fail-closed** (`rescan_coordination.py`): the edit re-reads the status
  under `SELECT ... FOR UPDATE` before deciding, and `detect_and_store` writes its terminal
  status only `WHERE redaction_status = 'processing'`. An edit that lands while a scan reads the
  OLD text makes that write lose; the file stays `pending` and the scan re-queues itself
  (`RedactionService.queue_rescan`). Before this, such a scan wrote `done` over the edit and cached the old
  text's spans for the edited segment. This holds on the warm path too: an edit whose detectors
  ran cleanly still re-marks a `processing` file `pending`. **The queue still drains**:
  `detect_and_store` never writes `pending` itself, so a re-queue happens only while edits keep
  arriving. ⚠️ A failed publish leaves the file `pending` with nothing queued, and later edits
  ride it (withheld, never read as clean); recovery is the same as for a stranded lazy claim
  (`redaction_gate.claim_and_dispatch_redaction_scan`'s docstring). Blocking is `blocking_detector_failures`
  against the **file owner's** policy (the subject `llm_guard` uses — the editor may be an admin
  whose own redaction is off), so a CPU-only deployment that never enabled `pii` is untouched.
  Pinned by `tests/redaction/test_segment_edit_redetection.py`, `test_segment_edit_request_path.py`
  (one commit, publishes after it) and `test_rescan_coordination.py` (the conditional write).

- **⚠️ There are now FOUR live detector callers in the API process, and the newest is a
  SEARCH request** (`search/snippet_redaction`, issue #86). Search snippets come from the
  `transcript_chunks` index, which stores transcript text UNREDACTED, so they carry PII; the
  masker there ran `profanity` + `custom` only and its docstring asserted "this path never
  carries PII spans", so a user whose policy masked **only** `pii` intersected to the empty
  set and read every snippet verbatim. Three consequences for this package:
  - **It is a live-detection path, not a cached-span one, so `redaction_status` is
    irrelevant to it.** No stored offset addresses a snippet: a snippet is a highlighted,
    HTML-escaped, re-fragmented rendering of `transcript_segment.text`. Do not "fix" it by
    adding a status gate — there is nothing cached for the gate to protect.
  - **⚠️ It must call `detect_segment_spans` ONCE PER SNIPPET.** Batching a page's snippets
    into shared `analyze()` calls is 2.2-3.0x faster and loses PII: `en_core_web_sm` reports
    each distinct `PERSON` **once per document**, so a repeated name is found in the first
    fragment and nowhere else. Measured through the live API, the batched version left the
    name in clear in 31 of the 32 snippets containing it. This is a property of the detector
    in this package, so it bites any future caller that batches — including anything that
    tries to speed up `detect_and_store`.
  - **The category gate is on `enabled_categories`, not on `enabled`.** Every other inline
    masker runs `detection_config_for_all()` — all detectors, whatever the user masks —
    because it is about to hand text to a provider. A search page was 0.8-2.1 s of Presidio
    and happens on every uncached query, so here a profanity-only user must not call it at
    all. That is the one deliberate divergence from `redaction_is_in_use`'s reasoning, which
    stays correct for the start-up probe: it fires for any redacting deployment.
