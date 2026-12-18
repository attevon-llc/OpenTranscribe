# app/services/redaction — PII / profanity / toxicity moderation

## Purpose

Detect profane / offensive / toxic words and PII, then mask them at every display and export
surface with `[CATEGORY]` placeholders. **The full original transcript always stays in the DB**
— masking is a read-time transform over cached detection *spans*, never a rewrite. Per-user
feature (Settings → Content Redaction) with an admin enforcement floor (Settings → Redaction
Policy) that can *force* PII/toxicity/profanity and mandate censored exports for everyone.

## Key files

- `spans.py` — `RedactionSpan` + **`apply_redactions`, the one read-time masker**. Pure (no I/O,
  no heavy deps) so it imports cleanly in the API process. Also `build_word_offsets` /
  `map_char_span_to_words`.
- `config.py` — `resolve_effective_config(db, user_id)` → `EffectiveRedactionConfig` (user
  `UserSetting` prefs ∪ admin `SystemSettings` `redaction.force_*` floor);
  `detection_config_for_all`, `detector_language_support`.
- **Org floor = stored ∪ resolver (#1279/#1280).** `core/tenant_limits.resolve_redaction_floor(db, organization_id)` unions the
  organization's STORED floor (`organization_policy.floor_*` columns, saved through `PATCH /org-admin/policy`) with whatever the
  registered `RedactionFloorResolver` returns, strictest wins (categories and PII entities unite, custom words dedupe
  case-insensitively, the lower toxicity threshold wins, the booleans OR). Forced custom words imply the `custom` category. Both
  then union with the global `redaction.force_*` floor in `config._apply_tenant_floor`, so a derived deployment that supplies
  floors from its own tables keeps working and an org admin's saved floor is never dropped by registering a resolver. The stored
  half is read on the caller's own session and a DB error PROPAGATES (an unreadable floor must not read as "no floor"); the
  resolver half stays best-effort. Personal scope (`organization_id=None`) never reads an organization row. The floor can only
  add. The Settings screen for it is not part of v0.6.0; the API field `redaction_floor` is.
- `service.py` — `RedactionService.detect_and_store` (detection, cached spans).
- `read_mask.py` — `mask_segment` / `is_segment_toxic`: the read-time mask, pure (no database).
- `edit_guard.py` — **a segment edit must not write a mask over the stored original** (E-1). The editor opens on the masked
  rendering; `files/segment_edit_guard.py` resolves the editor's policy as the transcript read does and refuses (422) a PUT
  carrying a placeholder (`[NAME]`, asterisks, blur markup, the masking-unavailable text) the stored text lacks. A revealed
  segment arrives unmasked and passes; the UI disables Edit while a segment shows applied redactions.
- **Word timings after an edit (E-2).** A text edit sets `segment.words = None` (the timings describe the old text) before
  re-detection. `spans.strict_word_offsets(text, words)` is the reader for anything that acts on audio (media redaction): it raises
  `StaleWordTimingsError` when words are missing, out of order, or do not cover the text, and never falls back to
  `build_word_offsets`'s search-from-the-start. Callers refuse or widen to the whole segment. Re-aligning through the engine's
  `Align` is a separate change.
- **Audio masking (#1196 phase 2) — `audio_mask.py`, `masked_media.py`, `masked_render.py`.** `audio_mask.intervals_for` is the
  pure decision: the spans `spans.active_spans` selects (the same rule `apply_redactions` uses), mapped to word times through
  `strict_word_offsets`, padded 150 ms, merged under 300 ms (`redaction_defaults.AUDIO_MASK_*`, constants, not settings); toxicity,
  stale or missing word timings and untimed words widen to the whole segment; an unreadable span raises `AudioMaskError`.
  `masked_media.decide_masked_media` answers NOT_MASKED / READY / RENDERING / WITHHELD for one reader and file (opt-in
  `redaction.mask_audio` or the `redaction.force_mask_audio` floor; scan pending or unreadable span withholds). The copy is
  `derived/{id}_{base}_amask_{fingerprint}.m4a|.mp4`, the fingerprint hashing the INTERVALS and style (everything of policy, spans,
  timings and reveal that reaches the audio), so `VideoProcessingService._masked_video_cache_keys` sweeps it with the original.
  `masked_render.render_masked_media` (task `redaction.render_masked_media`, `redaction` queue) re-resolves the policy at run time and calls the
  engine's `MediaService.Redact` through `engine_client/media_redact.py`; the engine streams the copy back and the backend uploads it
  (the engine has no storage write credentials). The routes are `api/masked_media_delivery.py`: stream URL (`playback: "redacted"`,
  202 + `Retry-After` while rendering, `forced` tells the client whether to block), downloads (every recording mode is answered with the copy;
  the burned-in export is rendered OVER the copy by its worker, `video_subtitle_burn`, never over the original, and its variant
  and cache key carry the audio fingerprint, `masked_media.burn_in_fingerprint`), speaker preview. `export_locked` removes every download reveal. Tests: `tests/redaction/test_audio_mask_intervals.py`,
  `test_masked_media_decision.py`.
- `rescan_coordination.py` — the hand-off between a segment edit and the worker's full re-scan:
  the row-locked status re-read, the conditional terminal write, the debounced re-queue.
- `egress_policy.py` — the policy for text bound for an LLM provider, one implementation for both
  egress planes: `egress_style` (forces `label`; `blur` wraps the ORIGINAL text, `first_letter` shows
  a character) and `for_remote_llm` (the remote-LLM PII floor, below). `resolve_llm_masking` and
  `chat/redactor` both call them; neither re-derives either rule.
- `export_policy.py` — **who** an export is masked for, **whether** it may be produced yet
  (`export_masking_is_pending`), and the policy digest that keys a cached burned-in render
  (`export_policy_fingerprint`). Its module docstring is the argument, not a summary — read it
  before adding an export surface.
- `coverage.py` — `uncovered_detectors(media_file, cfg)`: **which detectors a finished scan
  actually ran**, against what the policy relies on. The read half of
  `media_file.redaction_coverage` (`v392`). See the gotcha below.
- `detector_probe.py` — asks the engine (`AdminService.Capacity`) whether it serves the detectors and
  logs what it does not: on a daemon thread at API startup when this deployment redacts, and
  at `celery-redaction` start. Loads nothing.
- `detectors/` — `wordlist` (regex, read-time), `pii_engine` (`Text.DetectPii`: the engine's
  Presidio + spaCy `en_core_web_sm` ports, GLiNER with `pii_use_gliner`), `toxicity`
  (`Text.Classify`: `unitary/toxic-bert`; multilingual XLM-R for non-English), `llm`. The
  engine calls go through `app/engine_client/text.py`; see the gotcha below.

## Conventions / patterns

- **Detect-once, cache-forever.** Spans cache on `transcript_segment.redactions` + `.toxicity`.
  Enable/disable, categories, style, custom words, allowlist, PII-entity filter and toxicity
  threshold are all applied at *read* time — never a recompute. Only a segment text edit or a
  `REDACTION_MODEL_VERSION` bump re-detects.
- `detection_config_for_all()` deliberately ignores user/admin config (threshold `0.0`, all PII
  entities) so toggling a category later applies instantly.
- Overlapping spans merge; higher priority wins (`pii > toxicity > profanity > custom`).
- **A detector reports THREE outcomes, not two** (`detectors/DetectorUnavailableError`):
  found nothing (`[]`), ran and raised (a plain exception), could not run at all (that
  exception). The third used to be the first — v0.7.0's `pii_presidio._get_analyzer` caught an absent
  Presidio, returned `None`, and `detect_pii` returned `[]`, which is a clean segment. See the
  gotcha below; degrading to "no spans" is still what the *pipeline* does, but that is now a
  decision made where the policy lives. **`toxicity` follows the same three outcomes** (its
  `None` now means "blank text" and nothing else) — but with a different blocking disposition,
  because it produces no spans. See its gotcha below.
- NO `.env` vars for behavior; coded `DEFAULT_REDACTION_*` in `core/redaction_defaults.py`.
  `REDACTION_PII_USE_GLINER` (the GLiNER toggle's default) is the one model knob left; device,
  threads and batching are the engine's `[text]` config.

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
- Reveal via `?redact=false` → `cfg.reveal_categories(...)` in `api/endpoints/files/redaction_gate.py`
  (`_resolve_redaction_for_request`) and `files/subtitles.py`; both audited as
  `transcript.view_unredacted` through the single `reveal_audit.audit_unredacted_reveal` (the export
  half was missing until #85). **Admin-forced categories never reveal.**
- **The three EXPORT surfaces** (single-file subtitles, the bulk ZIP, burned-in subtitles) each
  take a **required** config and resolve the **requesting user's** policy — the two worker paths
  resolved none at all until #85 and ignored the `force_export_redacted` floor. The subject and
  timing arguments live in `export_policy.py`; the ORM-mutation/commit trap that comes with
  masking inside a Celery task is in `services/CLAUDE.md`. Tests:
  `tests/redaction/test_export_redaction_paths.py`.
- Settings `api/endpoints/redaction_settings.py` (`/user-settings/redaction`,
  `/admin/redaction-policy`); UI `ContentRedactionSettings.svelte` / `RedactionPolicySettings.svelte`.
  Migrations `v364_add_content_redaction` and `v392_add_redaction_coverage`;
  `redaction_{start,end}_ms` on `FilePipelineTiming`.
- Tests: `tests/redaction/` (GPU-free; `test_detector_unavailability.py` pins the three detector
  outcomes and both `detect_and_store` dispositions, `test_scan_coverage.py` drives the real
  pre-LLM egress path — `resolve_llm_masking` → `build_full_transcript` — and carries the four
  controls that keep the gate narrow), `tests/integration/test_redaction_pipeline.py`,
  `tests/e2e/test_redaction_e2e.py`, fixtures `tests/fixtures/redaction/`. ML detector tests are
  `@pytest.mark.models`. Docs: `docs-site/docs/features/content-redaction.md`.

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
  claims to prove a leak must use PII the detector actually detects.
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
- **`transcript_builders.mask_segment_text` fails CLOSED** — a masking error yields
  `REDACTION_LLM_FAILSAFE_TEXT` (`[redacted — masking unavailable]`), never the original text. It used to return the
  input, which turned any masking bug into a silent leak. `build_speaker_segments` masks *before*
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
