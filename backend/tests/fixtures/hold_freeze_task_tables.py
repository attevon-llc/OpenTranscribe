"""Celery-task tables of the legal-hold freeze gate (``unit/test_hold_freeze_coverage.py``).

Pure data, split from the gate by concern: which task reaches the hold guard by which chain, and
why every other task cannot change a held file. A task the tables do not classify fails the gate.
"""

from __future__ import annotations

#: Task -> chain to the guard.
TASK_FREEZE_GUARDED: dict[str, tuple[str, ...]] = {
    # T1-T3 LLM writes.
    "tasks/summarization.py::summarize_transcript_task": (
        "tasks/summarization.py::summarize_transcript_task",
    ),
    "tasks/topic_extraction.py::extract_topics_task": (
        "tasks/topic_extraction.py::extract_topics_task",
    ),
    "tasks/topic_extraction.py::batch_extract_topics_task": (
        "tasks/topic_extraction.py::extract_topics_task",
    ),
    "tasks/speaker_identification_task.py::identify_speakers_llm_task": (
        "tasks/speaker_identification_task.py::identify_speakers_llm_task",
    ),
    # T4 auto-label.
    "tasks/auto_labeling.py::group_batch_files_task": (
        "services/auto_label_service.py::group_batch_by_topics",
    ),
    "tasks/auto_labeling.py::retroactive_auto_label_task": (
        "tasks/auto_labeling.py::pending_suggestion_ids",
    ),
    "tasks/auto_labeling.py::auto_label_batch_task": (
        "services/auto_label_service.py::auto_apply_suggestions",
    ),
    # T5 redaction: a rescan of a frozen file is skipped, its first scan is not (plan §3.4).
    "tasks/redaction_task.py::redaction_detect_task": (
        "tasks/redaction_task.py::redaction_detect_task",
    ),
    "tasks/redaction_task.py::redaction_reindex_all_task": (
        "tasks/redaction_task.py::redaction_reindex_all_task",
    ),
    # T7 a manual speaker re-detection replaces speakers.
    "tasks/rediarize_task.py::rediarize_task": ("tasks/rediarize_task.py::rediarize_task",),
    # T8 writes dispatched after the initial run: speaker attributes and cross-file matching.
    "tasks/speaker_attribute_task.py::detect_speaker_attributes_task": (
        "tasks/speaker_attribute_task.py::detect_speaker_attributes_task",
    ),
    "tasks/speaker_attribute_migration_task.py::migrate_speaker_attributes_task": (
        "tasks/speaker_attribute_migration_task.py::_orchestrate_attributes",
        "tasks/speaker_attribute_migration_task.py::_reset_all_speaker_attributes",
    ),
    "tasks/speaker_attribute_migration_task.py::detect_speaker_attributes_batch_task": (
        "tasks/speaker_attribute_migration_task.py::write_prepared_gender",
        "tasks/hold_skip.py::file_is_frozen",
    ),
    "tasks/combined_speaker_analysis_task.py::analyze_speakers_combined_batch_task": (
        "tasks/combined_speaker_analysis_task.py::_combined_result_writer",
        "tasks/speaker_attribute_migration_task.py::write_prepared_gender",
    ),
    "tasks/speaker_update_task.py::process_speaker_update_background": (
        "tasks/speaker_update_task.py::_run_matching_step",
        "tasks/speaker_update_task.py::_rescore_against_profile",
        "api/endpoints/speaker_update.py::trigger_retroactive_matching",
        "api/endpoints/speaker_update.py::_load_candidates",
        "services/speaker_label_queries.py::candidate_speaker_rows",
    ),
    # Recovered titles never overwrite a held file's.
    "tasks/recovery_tasks.py::youtube_metadata_backfill": (
        "tasks/recovery_tasks.py::youtube_metadata_backfill",
    ),
    "tasks/recovery_tasks.py::media_duration_backfill": (
        "tasks/recovery_tasks.py::media_duration_backfill",
        "tasks/recovery_tasks.py::_read_duration_candidates",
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

TASK_EXEMPT: dict[str, str] = {
    **{
        k: _T_VOICEPRINT_UPGRADE
        for k in (
            "tasks/voiceprint_upgrade/step.py::voiceprint_upgrade_step",
            "tasks/voiceprint_upgrade/step.py::voiceprint_upgrade_reembed_speaker",
            "tasks/voiceprint_upgrade/step.py::voiceprint_upgrade_watchdog",
        )
    },
    **{
        k: _T_DERIVED
        for k in (
            "tasks/analytics.py::analyze_transcript_task",
            "tasks/embedding_consistency_repair.py::speaker_embedding_consistency_repair_batch_task",
            "tasks/embedding_migration_v4.py::check_migration_status_task",
            "tasks/embedding_migration_v4.py::migrate_speaker_embeddings_v4_task",
            "tasks/embedding_migration_v4.py::extract_v4_embeddings_batch_task",
            "tasks/embedding_migration_v4.py::extract_v4_embeddings_task",
            "tasks/embedding_migration_v4_finalize.py::finalize_v4_migration_task",
            "tasks/combined_speaker_analysis_task.py::migrate_speakers_combined_task",
            "tasks/imohash_recompute.py::recompute_all",
            "tasks/ingest_artifacts_task.py::generate_file_facts_task",
            "tasks/opensearch_integrity_task.py::opensearch_orphan_cleanup_task",
            "tasks/playback_migration.py::retire_legacy_playback_renditions",
            "tasks/playback_migration.py::backfill_playback_profiles",
            "tasks/playback_purge.py::purge_playback_cache_task",
            "tasks/privacy_label_resync_task.py::privacy_label_resync_task",
            "tasks/reindex_task.py::reindex_transcripts_task",
            "tasks/reindex_task.py::reindex_batch_task",
            "tasks/chunk_rebuild_task.py::start_chunk_rebuild_task",
            "tasks/chunk_rebuild_task.py::chunk_rebuild_batch_task",
            "tasks/chunk_rebuild_task.py::finalize_chunk_rebuild_task",
            "tasks/chunk_rebuild_task.py::rollback_chunk_rebuild_task",
            "tasks/chunk_rebuild_task.py::maintain_chunk_index_task",
            "tasks/tenant_move_task.py::start_tenant_move_task",
            "tasks/tenant_move_task.py::tenant_move_batch_task",
            "tasks/tenant_move_task.py::finalize_tenant_move_task",
            "tasks/tenant_move_task.py::rollback_tenant_move_task",
            "tasks/tenant_move_task.py::maintain_tenant_moves_task",
            "tasks/chunk_copy_task.py::poll_chunk_copy_task",
            "tasks/rename_digest_task.py::regenerate_rename_digests",
            "tasks/rename_propagation_task.py::propagate_speaker_rename",
            "tasks/rename_propagation_task.py::propagate_title_rename",
            "tasks/search_availability_task.py::availability_reconcile",
            "tasks/org_content_transfer_task.py::restamp",
            "tasks/search_file_field_tasks.py::update_file_access_index",
            "tasks/search_file_field_tasks.py::update_file_tags_index",
            "tasks/search_file_field_tasks.py::index_file_summary",
            "tasks/search_index_sweep_task.py::search_index_sweep_task",
            "tasks/search_indexing_task.py::index_transcript_search_task",
            "tasks/search_indexing_task.py::backfill_speaker_id_fields_task",
            "tasks/search_maintenance_task.py::search_index_maintenance_task",
            "tasks/search_maintenance_task.py::search_index_selfheal_task",
            "tasks/search_maintenance_task.py::neural_search_bootstrap_task",
            "tasks/speaker_profile_sync_task.py::speaker_profile_opensearch_sync_task",
            "tasks/search_reembed_task.py::reembed_degraded_files_task",
            "tasks/speaker_clustering.py::cluster_speakers_for_file",
            "tasks/speaker_clustering.py::recluster_all_speakers",
            "tasks/speaker_embedding_consistency.py::speaker_embedding_consistency_check_task",
            "tasks/speaker_embedding_migration.py::normalize_speaker_embeddings_task",
            "tasks/thumbnail.py::generate_thumbnail_task",
            "tasks/thumbnail_migration.py::migrate_thumbnails_to_webp",
            "tasks/thumbnail_migration.py::backfill_missing_thumbnails",
            "tasks/waveform.py::generate_waveform_task",
            "tasks/waveform_generation.py::generate_waveform_data_task",
        )
    },
    "tasks/speaker_merge_task.py::process_speaker_merge_background": _T_FINISH,
    # Queued by the segment text edit (PUT .../transcript/segments/{uuid}) after its freeze guard.
    "tasks/segment_realign_task.py::realign_edited_segment": _T_FINISH,
    "tasks/speaker_embedding_reassignment_task.py::update_speaker_embedding_on_reassignment": (
        _T_FINISH
    ),
    **{
        k: _T_INITIAL
        for k in (
            "tasks/speaker_embedding_task.py::extract_speaker_embeddings_task",
            "tasks/transcription/cancellation.py::reconcile_cancellation",
            "tasks/transcription/core.py::transcribe_gpu_task",
            "tasks/transcription/cpu_task.py::transcribe_cpu_task",
            "tasks/transcription/diarize_task.py::diarize_gpu_task",
            "tasks/transcription/engine_save.py::engine_save",
            "tasks/transcription/engine_task.py::engine_job",
            "tasks/transcription/enrich.py::enrich_and_dispatch",
            "tasks/transcription/pipeline_error.py::on_pipeline_error",
            "tasks/transcription/postprocess.py::finalize_transcription",
            "tasks/transcription/postprocess.py::flush_pipeline_timing_tail",
            "tasks/transcription/preprocess.py::preprocess_for_transcription",
        )
    },
    **{
        k: _T_DESTROY
        for k in (
            "tasks/cleanup.py::cleanup_expired_files",
            "tasks/erasure_reconciliation.py::erasure_reconciliation_sweep",
            "tasks/erasure_reconciliation.py::erasure_execute_due",
            "tasks/erasure_receipt_reverify.py::erasure_receipt_reverify",
            "tasks/privacy_purge_task.py::privacy_purge_task",
            "tasks/privacy_purge_task.py::privacy_purge_reverify_task",
            "tasks/trash.py::purge_trash",
            "tasks/trash.py::purge_trash_now",
            "tasks/voiceprint_retention.py::voiceprint_retention_sweep",
            "tasks/storage_orphan_sweep_task.py::storage_orphan_sweep_task",
        )
    },
    **{
        k: _T_EXPORT
        for k in (
            "tasks/media_download.py::prepare_media_download_task",
            "tasks/media_download.py::prepare_bulk_subtitles_task",
            "tasks/redaction_media_task.py::render_masked_media_task",
            "tasks/transcript_document.py::prepare_transcript_document_task",
            "tasks/baseline_export.py::export_baseline_task",
            "tasks/baseline_export.py::compare_baseline_task",
        )
    },
    **{
        k: _T_SYSTEM
        for k in (
            "tasks/account_lifecycle.py::run_account_inactivity_sweep",
            "tasks/audit_outbox_relay.py::audit_outbox_relay",
            "tasks/audit_retention.py::audit_retention_sweep",
            "tasks/backup_tasks.py::check_backup_schedule",
            "tasks/backup_tasks.py::run_backup",
            "tasks/backup_tasks.py::check_mirror_schedule",
            "tasks/backup_tasks.py::run_media_mirror",
            "tasks/chat_retention.py::chat_retention_sweep",
            "tasks/cleanup.py::run_periodic_cleanup",
            "tasks/cleanup.py::run_deep_cleanup",
            "tasks/cleanup.py::system_health_check",
            "tasks/cleanup.py::orphan_upload_sweeper",
            "tasks/cleanup.py::scratch_janitor",
            "tasks/directory_sync_task.py::check_directory_sync_schedule",
            "tasks/directory_sync_task.py::run_directory_sync",
            "tasks/legal_retention.py::legal_acceptance_retention_sweep",
            "tasks/local_model_download.py::download_local_model_task",
            "tasks/session_cap.py::run_session_cap_sweep_task",
            "tasks/token_cleanup.py::cleanup_expired_refresh_tokens_task",
            "tasks/telemetry.py::usage_report_task",
            "tasks/tenant_backfill_task.py::backfill_organization_id_task",
            "tasks/utility.py::update_gpu_stats",
            "tasks/recovery_tasks.py::youtube_metadata_fetch",
            "tasks/watch_source_tasks.py::send_notification",
            "tasks/watch_source_tasks.py::cleanup_temp",
            "tasks/auth_mail_tasks.py::send_password_reset_mail",
            "tasks/auth_mail_tasks.py::send_email_verification_mail",
            "tasks/auth_mail_tasks.py::send_invitation_mail",
            "tasks/auth_mail_tasks.py::send_security_notice_mail",
        )
    },
    **{
        k: _T_INGEST
        for k in (
            "tasks/media_playlist_processing.py::process_youtube_playlist_task",
            "tasks/youtube_processing.py::process_youtube_url_task",
            "tasks/watch_source_tasks.py::scan_all",
            "tasks/watch_source_tasks.py::scan_single",
            "tasks/watch_source_tasks.py::stitch_and_import",
        )
    },
    **{
        k: _T_STATUS
        for k in (
            "tasks/cleanup.py::emergency_file_recovery",
            "tasks/recovery.py::startup_recovery_task",
            "tasks/recovery.py::recover_user_files_task",
            "tasks/recovery.py::reclaim_lost_tasks_task",
            "tasks/recovery.py::reclaim_orphaned_deliveries_task",
            "tasks/recovery.py::periodic_health_check_task",
        )
    },
}
