"""Celery-task tables of the legal-hold freeze gate (``unit/holds/test_hold_freeze_coverage.py``).

Pure data, split from the gate by concern: which task reaches the hold guard by which chain, and
why every other task cannot change a held file. A task the tables do not classify fails the gate.
"""

from __future__ import annotations

#: Task -> chain to the guard.
TASK_FREEZE_GUARDED: dict[str, tuple[str, ...]] = {
    # T1-T3 LLM writes.
    "tasks/summaries/summarization.py::summarize_transcript_task": (
        "tasks/summaries/summarization.py::summarize_transcript_task",
    ),
    "tasks/summaries/topic_extraction.py::extract_topics_task": (
        "tasks/summaries/topic_extraction.py::extract_topics_task",
    ),
    "tasks/summaries/topic_extraction.py::batch_extract_topics_task": (
        "tasks/summaries/topic_extraction.py::extract_topics_task",
    ),
    "tasks/speakers/speaker_identification_task.py::identify_speakers_llm_task": (
        "tasks/speakers/speaker_identification_task.py::identify_speakers_llm_task",
    ),
    # T4 auto-label.
    "tasks/tags/auto_labeling.py::group_batch_files_task": (
        "services/tags/auto_label_service.py::group_batch_by_topics",
    ),
    "tasks/tags/auto_labeling.py::retroactive_auto_label_task": (
        "tasks/tags/auto_labeling.py::pending_suggestion_ids",
    ),
    "tasks/tags/auto_labeling.py::auto_label_batch_task": (
        "services/tags/auto_label_service.py::auto_apply_suggestions",
    ),
    # T5 redaction: a rescan of a frozen file is skipped, its first scan is not (plan §3.4).
    "tasks/redaction/redaction_task.py::redaction_detect_task": (
        "tasks/redaction/redaction_task.py::redaction_detect_task",
    ),
    "tasks/redaction/redaction_task.py::redaction_reindex_all_task": (
        "tasks/redaction/redaction_task.py::_dispatch_reindex",
    ),
    # T7 a manual speaker re-detection replaces speakers.
    "tasks/diarization/rediarize_task.py::rediarize_task": (
        "tasks/diarization/rediarize_task.py::rediarize_task",
    ),
    # T8 writes dispatched after the initial run: speaker attributes and cross-file matching.
    "tasks/speakers/speaker_attribute_task.py::detect_speaker_attributes_task": (
        "tasks/speakers/speaker_attribute_task.py::detect_speaker_attributes_task",
    ),
    "tasks/embeddings/speaker_attribute_migration_task.py::migrate_speaker_attributes_task": (
        "tasks/embeddings/speaker_attribute_migration_task.py::_orchestrate_attributes",
        "tasks/embeddings/speaker_attribute_migration_task.py::_reset_all_speaker_attributes",
    ),
    "tasks/embeddings/speaker_attribute_migration_task.py::detect_speaker_attributes_batch_task": (
        "tasks/embeddings/speaker_attribute_migration_task.py::write_prepared_gender",
        "tasks/holds/hold_skip.py::file_is_frozen",
    ),
    "tasks/speakers/speaker_update_task.py::process_speaker_update_background": (
        "tasks/speakers/speaker_update_task.py::_run_matching_step",
        "tasks/speakers/speaker_update_task.py::_rescore_against_profile",
        "services/speakers/speaker_update.py::trigger_retroactive_matching",
        "services/speakers/speaker_update.py::_load_candidates",
        "services/speakers/speaker_label_queries.py::candidate_speaker_rows",
    ),
    # Recovered titles never overwrite a held file's.
    "tasks/storage/recovery_tasks.py::youtube_metadata_backfill": (
        "tasks/storage/recovery_tasks.py::youtube_metadata_backfill",
    ),
    "tasks/storage/recovery_tasks.py::media_duration_backfill": (
        "tasks/storage/recovery_tasks.py::media_duration_backfill",
        "tasks/storage/recovery_tasks.py::_read_duration_candidates",
    ),
}

_T_DERIVED = (
    "rebuilds a derived copy (search index, embeddings, caches, analytics, thumbnails, waveform, "
    "facts/digest, cluster grouping): allowed on a held file (plan §3.1)"
)
_T_FINISH = (
    "finishes the derived side (voiceprints, search documents, caches) of a write the API "
    "already accepted; reached only after the route's freeze guard passed, and skipping it would "
    "leave the derived copies disagreeing with the preserved record"
)
_T_INITIAL = (
    "part of a file's initial processing run (status pending/processing): not frozen by "
    "definition (plan §3.1); a re-run is refused at its entry point"
)
_T_LIVE_RECORDING = (
    "writes the recording of a live session that has none yet (its file's storage_path is empty "
    "until the segments are assembled): the file's own initial processing, nothing to freeze"
)
_T_DESTROY = "a destroy sweep that never selects a held file (retention, trash, erasure)"
_T_EXPORT = "prepares an export or download: reading a held file stays allowed"
_T_SYSTEM = "system bookkeeping with no file's content (audit, sessions, backups, settings)"
_T_INGEST = "imports new files: there is no existing (held) file to change"
_T_STATUS = (
    "status bookkeeping of stuck or lost tasks; a re-run it triggers goes through "
    "reset_file_for_retry, which refuses a held file"
)

#: Wave E open question O-2 is PENDING the owner, so the upgrade fails closed on holds: it only
#: ADDS a v5 copy of a held file's voiceprint (from the unchanged audio and timestamps; no
#: transcript, name or link changes), never erases a held profile's centroid, and pauses with
#: ``held_voiceprints_unmigrated`` instead of deleting a legacy index while any held voice has no
#: v5 copy (``services/voiceprint_upgrade/held.py``). Nothing held is destroyed or altered.
_T_VOICEPRINT_UPGRADE = (
    "only adds v5 copies of a held file's voiceprints and refuses to delete a legacy index while "
    "a held voice lacks one (fail closed until the owner rules on O-2); changes no transcript, "
    "name or link and erases no held centroid"
)

#: The one-time chat provenance backfill (issue #1213) destroys answer text, so it is not the
#: harmless derived-copy rebuild of ``_T_DERIVED``.
_T_CHAT_BACKFILL = (
    "one-time repair of derived chat answers: links each answer to the recordings of the earlier "
    "answers it replayed and withdraws answer text (including answers linked to a held file's "
    "recording) that an erasure already completed should have reached, exactly what the live "
    "erasure path does to derived chat content; it changes no file, transcript, hold or "
    "recording, and a hold defers destroying a file, not the removal of text derived from an "
    "erased one"
)

#: The release's re-queue of the content work a takedown stood down (D-046).
_T_RELEASE_REQUEUE = (
    "only queues redaction and speaker attribute detection for a released file; each of those "
    "tasks checks the freeze itself"
)

TASK_EXEMPT: dict[str, str] = {
    "tasks/transcription/enrich.py::restart_released_content": _T_RELEASE_REQUEUE,
    "tasks/chat/source_backfill.py::backfill_chat_sources": _T_CHAT_BACKFILL,
    **dict.fromkeys(
        (
            "tasks/voiceprint_upgrade/step.py::voiceprint_upgrade_step",
            "tasks/voiceprint_upgrade/step.py::voiceprint_upgrade_reembed_speaker",
            "tasks/voiceprint_upgrade/step.py::voiceprint_upgrade_watchdog",
        ),
        _T_VOICEPRINT_UPGRADE,
    ),
    **dict.fromkeys(
        (
            "tasks/files/analytics.py::analyze_transcript_task",
            "tasks/files/imohash_recompute.py::recompute_all",
            "tasks/ingest_artifacts/ingest_artifacts_task.py::generate_file_facts_task",
            "tasks/search/opensearch_integrity_task.py::opensearch_orphan_cleanup_task",
            "tasks/playback/playback_migration.py::retire_legacy_playback_renditions",
            "tasks/playback/playback_migration.py::backfill_playback_profiles",
            "tasks/playback/playback_purge.py::purge_playback_cache_task",
            "tasks/playback/playback_pre_render.py::pre_render_playback",
            "tasks/playback/playback_pre_render.py::backfill_pre_render_playback",
            "tasks/privacy/privacy_label_resync_task.py::privacy_label_resync_task",
            "tasks/search/reindex_task.py::reindex_transcripts_task",
            "tasks/search/reindex_task.py::reindex_batch_task",
            "tasks/search/chunk_rebuild_task.py::start_chunk_rebuild_task",
            "tasks/search/chunk_rebuild_task.py::chunk_rebuild_batch_task",
            "tasks/search/chunk_rebuild_task.py::finalize_chunk_rebuild_task",
            "tasks/search/chunk_rebuild_task.py::rollback_chunk_rebuild_task",
            "tasks/search/chunk_rebuild_task.py::maintain_chunk_index_task",
            "tasks/search/tenant_move_task.py::start_tenant_move_task",
            "tasks/search/tenant_move_task.py::tenant_move_batch_task",
            "tasks/search/tenant_move_task.py::finalize_tenant_move_task",
            "tasks/search/tenant_move_task.py::rollback_tenant_move_task",
            "tasks/search/tenant_move_task.py::maintain_tenant_moves_task",
            "tasks/search/chunk_copy_task.py::poll_chunk_copy_task",
            "tasks/search/rename_digest_task.py::regenerate_rename_digests",
            "tasks/search/rename_propagation_task.py::propagate_speaker_rename",
            "tasks/search/rename_propagation_task.py::propagate_title_rename",
            "tasks/search/search_availability_task.py::availability_reconcile",
            "tasks/organizations/org_content_transfer_task.py::restamp",
            "tasks/search/search_file_field_tasks.py::update_file_access_index",
            "tasks/search/search_file_field_tasks.py::update_file_access_index_for_collection",
            "tasks/search/search_file_field_tasks.py::update_file_tags_index",
            "tasks/search/search_file_field_tasks.py::index_file_summary",
            "tasks/search/search_index_sweep_task.py::search_index_sweep_task",
            "tasks/search/search_indexing_task.py::index_transcript_search_task",
            "tasks/search/search_maintenance_task.py::search_index_maintenance_task",
            "tasks/search/search_maintenance_task.py::search_index_selfheal_task",
            "tasks/search/search_maintenance_task.py::neural_search_bootstrap_task",
            "tasks/speakers/speaker_profile_sync_task.py::speaker_profile_opensearch_sync_task",
            "tasks/search/search_reembed_task.py::reembed_degraded_files_task",
            "tasks/clustering/speaker_clustering.py::cluster_speakers_for_file",
            "tasks/clustering/speaker_clustering.py::recluster_all_speakers",
            "tasks/embeddings/speaker_embedding_migration.py::normalize_speaker_embeddings_task",
            "tasks/media/thumbnail.py::generate_thumbnail_task",
            "tasks/media/thumbnail_migration.py::migrate_thumbnails_to_webp",
            "tasks/media/thumbnail_migration.py::backfill_missing_thumbnails",
            "tasks/media/waveform_generation.py::generate_waveform_data_task",
        ),
        _T_DERIVED,
    ),
    "tasks/speakers/speaker_merge_task.py::process_speaker_merge_background": _T_FINISH,
    # Queued by the segment text edit (PUT .../transcript/segments/{uuid}) after its freeze guard.
    "tasks/transcripts/segment_realign_task.py::realign_edited_segment": _T_FINISH,
    "tasks/speakers/speaker_embedding_reassignment_task.py::update_speaker_embedding_on_reassignment": (
        _T_FINISH
    ),
    **dict.fromkeys(
        (
            "tasks/speakers/speaker_embedding_task.py::extract_speaker_embeddings_task",
            "tasks/transcription/cancellation.py::reconcile_cancellation",
            "tasks/transcription/core.py::transcribe_gpu_task",
            "tasks/transcription/engine_save.py::engine_save",
            "tasks/transcription/engine_task.py::engine_job",
            "tasks/transcription/enrich.py::enrich_and_dispatch",
            "tasks/transcription/pipeline_error.py::on_pipeline_error",
            "tasks/transcription/postprocess.py::finalize_transcription",
            "tasks/transcription/postprocess.py::flush_pipeline_timing_tail",
            "tasks/transcription/preprocess.py::preprocess_for_transcription",
        ),
        _T_INITIAL,
    ),
    "tasks/live/live_assembly.py::assemble_live_archive": _T_LIVE_RECORDING,
    "tasks/live/live_sweeper.py::redispatch_live_assembly": _T_LIVE_RECORDING,
    **dict.fromkeys(
        (
            "tasks/files/cleanup.py::cleanup_expired_files",
            "tasks/privacy/erasure_reconciliation.py::erasure_reconciliation_sweep",
            "tasks/privacy/erasure_reconciliation.py::erasure_execute_due",
            "tasks/erasure_receipt/erasure_receipt_reverify.py::erasure_receipt_reverify",
            "tasks/privacy/privacy_purge_task.py::privacy_purge_task",
            "tasks/privacy/privacy_purge_task.py::privacy_purge_reverify_task",
            "tasks/trash/trash.py::purge_trash",
            "tasks/trash/trash.py::purge_trash_now",
            "tasks/privacy/voiceprint_retention.py::voiceprint_retention_sweep",
            "tasks/privacy/privacy_retention.py::privacy_retention_sweep",
            "tasks/storage/storage_orphan_sweep_task.py::storage_orphan_sweep_task",
            "tasks/live/live_sweeper.py::sweep_live_sessions",
            "tasks/live/live_sweeper.py::sweep_orphan_live_archives",
        ),
        _T_DESTROY,
    ),
    **dict.fromkeys(
        (
            "tasks/files/media_download.py::prepare_media_download_task",
            "tasks/files/media_download.py::prepare_bulk_subtitles_task",
            "tasks/privacy/privacy_export_task.py::privacy_export_build_task",
            "tasks/redaction/redaction_media_task.py::render_masked_media_task",
            "tasks/transcript_document/transcript_document.py::prepare_transcript_document_task",
        ),
        _T_EXPORT,
    ),
    **dict.fromkeys(
        (
            "tasks/accounts/account_lifecycle.py::run_account_inactivity_sweep",
            "tasks/audit/audit_outbox_relay.py::audit_outbox_relay",
            "tasks/audit/audit_retention.py::audit_retention_sweep",
            "tasks/backup/backup_tasks.py::check_backup_schedule",
            "tasks/backup/backup_tasks.py::run_backup",
            "tasks/backup/backup_tasks.py::check_mirror_schedule",
            "tasks/backup/backup_tasks.py::run_media_mirror",
            "tasks/chat/chat_retention.py::chat_retention_sweep",
            "tasks/files/cleanup.py::orphan_upload_sweeper",
            "tasks/files/cleanup.py::scratch_janitor",
            "tasks/auth/directory_sync_task.py::check_directory_sync_schedule",
            "tasks/auth/directory_sync_task.py::run_directory_sync",
            "tasks/accounts/legal_retention.py::legal_acceptance_retention_sweep",
            "tasks/auth/session_cap.py::run_session_cap_sweep_task",
            "tasks/auth/token_cleanup.py::cleanup_expired_refresh_tokens_task",
            "tasks/system/telemetry.py::usage_report_task",
            "tasks/system/utility.py::update_gpu_stats",
            "tasks/storage/recovery_tasks.py::youtube_metadata_fetch",
            "tasks/watch_sources/watch_source_tasks.py::send_notification",
            "tasks/watch_sources/watch_source_tasks.py::cleanup_temp",
            "tasks/auth/auth_mail_tasks.py::send_password_reset_mail",
            "tasks/auth/auth_mail_tasks.py::send_email_verification_mail",
            "tasks/auth/auth_mail_tasks.py::send_invitation_mail",
            "tasks/auth/auth_mail_tasks.py::send_security_notice_mail",
        ),
        _T_SYSTEM,
    ),
    **dict.fromkeys(
        (
            "tasks/media_sources/media_playlist_processing.py::process_youtube_playlist_task",
            "tasks/media_sources/youtube_processing.py::process_youtube_url_task",
            "tasks/watch_sources/watch_source_tasks.py::scan_all",
            "tasks/watch_sources/watch_source_tasks.py::scan_single",
            "tasks/watch_sources/watch_source_tasks.py::stitch_and_import",
            "tasks/transcript_import/transcript_import_task.py::ingest_transcript_task",
        ),
        _T_INGEST,
    ),
    **dict.fromkeys(
        (
            "tasks/jobs/recovery.py::startup_recovery_task",
            "tasks/jobs/recovery.py::recover_user_files_task",
            "tasks/jobs/recovery.py::reclaim_lost_tasks_task",
            "tasks/jobs/recovery.py::reclaim_orphaned_deliveries_task",
            "tasks/jobs/recovery.py::periodic_health_check_task",
        ),
        _T_STATUS,
    ),
}
