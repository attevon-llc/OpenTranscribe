# Task conventions: fan-out, provenance, progress, quarantine

Moved from `backend/app/tasks/CLAUDE.md`.

- **A fan-out message carries its own ids, never the run's whole set** (#1337 load test:
  ~4,000 messages of ~117 MB, Redis at 52 GB). A batch names
  only its own files' speakers (≤25 files, ≤400 speakers). `tests/unit/tooling/test_fanout_dispatch_payload_guard.py` fails on any dispatch loop
  that passes a collection built outside the loop. A multi-task run flag is a **run-scoped
  lease** (token = run id, `redis_lease.adopt_lease_lock` in later tasks): renewed by the orchestrator's heartbeat and by each batch, released only by
  the batch completing THAT run; a batch of a superseded run stands down. Same rule as
  `reindex_run_state._release_reindex_lock`.

- **A stage that completes a processing step records it, in its own write session** (#1229):
  `services/file_provenance.record_stage(db, file_id, "<step>", **facts)` (or one of its
  `record_*` wrappers). Current call sites: `transcription/storage.update_media_file_transcription_status`
  (`record_transcription_run`: new run + transcription + inline/parallel speaker detection,
  with the plan's diarization engine, execution and merge passed down from `finalize._process_and_save_critical`),
  `rediarize_task._save` (`record_diarization`, same session as the re-split segments, with the
  plan's engine so a vendor's own id is never read as this server's engine),
  `transcription/postprocess._process_native_embeddings` and
  `transcription/embeddings._process_speaker_embeddings_native` (`record_inline_voiceprints`),
  `speaker_embedding_task._match_and_finalize_embeddings` (`voiceprints`, facts from the
  extractor's `Voiceprints`, incl. its `backend`),
  `summarization._persist_summary`, `TopicExtractionService._persist_extraction`,
  `speaker_identification_task._store_speaker_predictions` (the LLM facts are resolved in the
  no-session phase and handed to the write). A new or replacement stage must keep the call;
  `tests/unit/transcription/test_file_provenance_hooks.py` runs each site for real and
  `test_pipeline_execution_matrix.py::test_every_stage_of_a_run_records_what_it_ran` runs the
  chain per executable plan cell.

- **Every transcription progress frame names its sub-stage.** `transcription_status`
  processing frames carry `stage` (`prepare|transcribe|diarize|finalize|speakers`) from
  `core/enums.TranscriptionStage`, the one vocabulary the engine's `emit` also uses; the
  notification card renders steps from it, never from the percent. Pass
  `stage=TranscriptionStage.X` to every `send_progress_notification` call, and give an
  engine-driven progress closure a `stage` parameter (defaulting to its task's stage) so
  `adapt_legacy` forwards the engine's. `tests/unit/notifications/test_transcription_stage_wire.py` lists
  every call site with its stage and fails on a new one without a row; the mapping
  (including `rediarize_task`'s diarize -> finalize -> speakers) is in
  `docs/design/consolidated_processing_notification_plan.md`.

- **Every per-file task that runs after the transcript is committed reports its state through
  `services/files/post_processing_status.py`, never an ad-hoc event.** Decorate the task with
  `@tracks_post_processing(PostProcessingTask.X, file_param=...)` (start + outcome from the
  returned `{"status": ...}`; a `Retry` reports nothing), use `reporting_step()` for a step inside
  another task, report `QUEUED`/`SKIPPED` where you decide whether to dispatch it (the enrichment
  fan-out does this as one plan), and report a hand-off BEFORE the parent's own outcome. A task
  that returns `success` when it did nothing must return `skipped` instead (the summary's no-LLM
  path does). That is what lets the notification card say "Complete" truthfully; the old
  `enrichment_task_complete` reported search indexing done at dispatch time. Keys:
  `core/enums.PostProcessingTask`; a new key also needs a card tier (frontend
  `POST_PROCESSING_TIERS`), pinned by `tests/unit/speakers/test_post_processing_status.py`.
- **Any WebSocket event naming a `MediaFile` must go through
  `app/services/notifications/file_ws_event.py:send_ws_event_for_file`, never the raw `send_ws_event`**
  (issue #908). `send_ws_event` has no notion of quarantine at all — a filename, title, or
  speaker-display-name event pushed with it can disclose a taken-down file to a non-admin
  recipient even though the file already 404s on every read surface. The wrapper consults
  `file_availability.is_notification_suppressed` (by file id), `_for_uuid` (by UUID — most
  tasks here hold only a UUID), or `filter_suppressed_file_uuids` (a multi-file event); pass
  exactly one of `file_id=`/`file_uuid=`/`file_uuids=` or it raises `TypeError`.
  `tests/unit/tooling/test_ws_event_quarantine_discipline.py` is the structural gate — an
  allowlist-with-written-reason covers the small set of genuinely corpus-wide events
  (admin-migration progress counters, cache invalidation) that carry no single file's identity.
- **A task that re-reads a `MediaFile` by id must re-apply the quarantine gate.**
  `media_download.py`'s two tasks are the worked examples (issue #818):
  `prepare_media_download_task` wraps its file read in `file_availability.exclude_unavailable`,
  and `prepare_bulk_subtitles_task` passes `include_quarantined` through to
  `SubtitleService.build_subtitle_archive`, which skips a taken-down file rather than
  exporting it. Both re-resolve the admin bypass at RUN time via
  `takedown_service.is_review_admin(db, user_id)` — a task holds a user id, never a `User`,
  and a role captured at dispatch cannot reflect a privilege change made in the gap.
- **`transcript_document.py` (`download.prepare_transcript_document`, #1278)** renders one
  transcript to DOCX or PDF on the `download` queue. `max_retries=0` and a 300 s soft limit
  (`DOCUMENT_EXPORT_SOFT_TIME_LIMIT_S`): a retry would re-run an audited, policy-resolving render, so
  a failure is cached (`bulk_export_result:{job}`) and published once with a `reason` slug from
  `download_events.DOCUMENT_EXPORT_ERRORS`. It holds a short DB session only for
  `transcript_document.build.prepare_document` (which resolves the redaction policy from a
  `user_id` at run time and re-checks quarantine and scan state), then renders with no session
  open, because a long PDF takes about a minute. Result delivery rides the existing bulk-export SSE
  channel; the object lands under the `bulk/` prefix of the media bucket (1-day lifecycle).
