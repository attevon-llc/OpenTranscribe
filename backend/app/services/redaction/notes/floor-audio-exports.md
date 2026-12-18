# Redaction: org floor, edit guard, audio masking, exports

- **Org floor = stored ∪ resolver (#1279/#1280).** `core/tenant_limits.resolve_redaction_floor(db, organization_id)` unions the
  organization's STORED floor (`organization_policy.floor_*` columns, saved through `PATCH /org-admin/policy`) with whatever the
  registered `RedactionFloorResolver` returns, strictest wins (categories and PII entities unite, custom words dedupe
  case-insensitively, the lower toxicity threshold wins, the booleans OR). Forced custom words imply the `custom` category. Both
  then union with the global `redaction.force_*` floor in `config._apply_tenant_floor`, so a derived deployment that supplies
  floors from its own tables keeps working and an org admin's saved floor is never dropped by registering a resolver. The stored
  half is read on the caller's own session and a DB error PROPAGATES (an unreadable floor must not read as "no floor"); the
  resolver half stays best-effort. Personal scope (`organization_id=None`) never reads an organization row. The floor can only
  add. The Settings screen for it is not part of v0.6.0; the API field `redaction_floor` is.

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
