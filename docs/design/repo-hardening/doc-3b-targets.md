# DOC-3b target list: backend CLAUDE.md files (2026-12-18)

Rules for every file (D9 shape: purpose, key files, rules, traps, checks):

- Stays: a rule the code does not enforce, and every warning or incident lesson (kept verbatim in meaning).
- Moves to `<dir>/notes/<topic>.md` (not auto-loaded): long design detail, tables, history; a one-line pointer stays.
- Moves to `docs-site/docs/developer-guide/`: detail a page already owns; a pointer stays.
- Deleted: restated code, a path list a directory listing gives, text a guard or hook now enforces.
- Fixed: stale paths (`requirements-ci.txt`, `Dockerfile.lite`, flat `scripts/` paths, `deploy/compose/`, moved SQL modules, `task_utils`, `models/media.py`, `storage/minio_service`).

| File | Lines now | Over 200 | Backtick paths that do not resolve |
|---|---|---|---|
| `backend/CLAUDE.md` | 187 |  | core/constants.py |
| `backend/alembic/CLAUDE.md` | 138 |  | database/init_db.sql |
| `backend/app/api/CLAUDE.md` | 383 | yes | deps.py, endpoints/metrics.py, services/file_route_queries.py, services/upload_prepare_queries.py, services/file_list_filters.py, services/comment_queries.py, services/transcript_segment_queries.py, services/formatting_service.py, endpoints/pipeline_settings.py, tasks/media_download.py, endpoints/migration_stop.py |
| `backend/app/api/endpoints/CLAUDE.md` | 161 |  | tasks/storage_orphan_sweep_task.py, endpoints/asr_local_model.py, services/asr_provider_policy.py, services/org_audit_view.py, endpoints/org_admin_audit.py, endpoints/org_admin_policy.py, endpoints/org_admin_search_model.py, endpoints/search_spaces.py, endpoints/search_spaces.py, core/search_model_baselines.py, endpoints/privacy.py, endpoints/self_erasure.py, services/self_erasure_service.py, endpoints/admin_takedown_notices.py, endpoints/org_admin_takedown.py, endpoints/org_admin_holds.py, services/content_hold_service.py, services/hold_guard.py, endpoints/admin_holds.py, services/content_hold_records.py, services/content_hold_service.py, endpoints/admin_audit_content_access.py, endpoints/admin_audit_integrity.py |
| `backend/app/api/endpoints/scim/CLAUDE.md` | 26 |  | services/scim_service.py |
| `backend/app/api/endpoints/tags/CLAUDE.md` | 62 |  | services/tag_scope.py, services/tag_scope.py, services/auto_label_service.py, services/tag_bulk.py |
| `backend/app/auth/CLAUDE.md` | 398 | yes | services/auth_config_service.py, services/platform_bypass.py, api/endpoints/support_access.py, plans/session-ownership-decision.md, services/account_security_service.py, services/account_security_service.py, websockets.py |
| `backend/app/auth/oidc/CLAUDE.md` | 44 |  | - |
| `backend/app/auth/proxy/CLAUDE.md` | 38 |  | - |
| `backend/app/core/CLAUDE.md` | 399 | yes | settings_security/storage/search/identity/providers/capacity/, services/notes/llm-features.md, services/notes/note-templates.md, services/search/search_cache.py |
| `backend/app/db/CLAUDE.md` | 400 | yes | database/init_db.sql, services/llm_budget.py, services/file_availability.py, services/hidden_media_service.py, services/organization_owner.py, app/tasks/document_tasks.py, app/services/watch_sources/document_ingest.py, app/models/document.py, docs-site/docs/developer-guide/documents.md |
| `backend/app/internal_rpc/CLAUDE.md` | 70 |  | - |
| `backend/app/models/CLAUDE.md` | 204 | yes | core/constants.py, services/voiceprint_upgrade/repository.py, services/llm_task_queries.py, no-media/, services/takedown_authority.py |
| `backend/app/schemas/CLAUDE.md` | 134 |  | services/protected_media_plugins/mediacms.py, core/constants.py, services/formatting_service.py, stores/transcriptStore.ts, api/endpoints/auth_config.py |
| `backend/app/services/CLAUDE.md` | 400 | yes | opensearch_summary_service.py, tasks/opensearch_integrity_task.py, tasks/hold_skip.py, notes/note-templates.md, tasks/transcript_document.py, tasks/playback_migration.py, core/constants.py, api/endpoints/directory_sync_settings.py, api/endpoints/llm_config_helpers.py, api/endpoints/user_settings.py, core/constants.py |
| `backend/app/services/asr/CLAUDE.md` | 228 | yes | ../diarization/, ../diarization/CLAUDE.md, ../diarization/base.py, services/pipeline_plan.py, core/constants.py, services/asr_provider_policy.py |
| `backend/app/services/chat/CLAUDE.md` | 397 | yes | mapreduce.py, redaction/warmup.py |
| `backend/app/services/clustering/CLAUDE.md` | 25 |  | ../speaker_clustering_service.py |
| `backend/app/services/diarization/CLAUDE.md` | 235 | yes | ../asr/, ../asr/CLAUDE.md, services/pipeline_plan.py, services/pipeline_plan_inputs.py, api/endpoints/diarization_settings.py, ../asr/pyannote_provider.py, services/file_provenance.py, api/endpoints/user_settings.py, services/pipeline_plan_inputs.py |
| `backend/app/services/embeddings/CLAUDE.md` | 89 |  | ../search/space_queries.py, ../search/space_registry.py, ../search/space_routing.py |
| `backend/app/services/engine_roles/CLAUDE.md` | 59 |  | - |
| `backend/app/services/erasure_receipt/CLAUDE.md` | 98 |  | tasks/erasure_reconciliation.py, DATA_DIR/gdpr/, tasks/erasure_receipt_reverify.py |
| `backend/app/services/ingest_artifacts/CLAUDE.md` | 221 | yes | - |
| `backend/app/services/live/CLAUDE.md` | 85 |  | tasks/live_sweeper.py, live-parts/, tasks/live_assembly.py, tasks/live_sweeper.py, tasks/live_sweeper.py, api/endpoints/live.py |
| `backend/app/services/privacy/CLAUDE.md` | 129 |  | core/constants.py, tasks/privacy_retention.py, api/endpoints/privacy_rights.py, tasks/privacy_export_task.py, api/endpoints/privacy_consent.py |
| `backend/app/services/redaction/CLAUDE.md` | 370 | yes | tasks/redaction_task.py, api/endpoints/summarization.py, api/endpoints/redaction_settings.py, redaction/device.py |
| `backend/app/services/search/CLAUDE.md` | 400 | yes | ../opensearch_service/matching.py, ../opensearch_service/profiles.py, ../opensearch_service/clusters.py, ../speaker_matching/, ../profile_embedding_service.py, ../similarity_service.py, ../similarity_service.py, ../opensearch_service/, ../embeddings/CLAUDE.md, ../embeddings/CLAUDE.md, ../embeddings/CLAUDE.md, tasks/rename_propagation_task.py |
| `backend/app/services/search/indexing/CLAUDE.md` | 13 |  | ../indexing_service.py |
| `backend/app/services/speaker_matching/CLAUDE.md` | 283 | yes | tasks/privacy_label_resync_task.py, services/speaker_label_backfill.py, tasks/speaker_embedding_task.py, services/voiceprint_extractor.py |
| `backend/app/services/transcript_document/CLAUDE.md` | 117 |  | tasks/transcript_document.py, bulk/ |
| `backend/app/services/transcript_import/CLAUDE.md` | 54 |  | tasks/transcript_import_task.py |
| `backend/app/services/transcripts/transcript_realign/CLAUDE.md` | 15 |  | - |
| `backend/app/services/voiceprint_upgrade/CLAUDE.md` | 76 |  | services/post_processing_status.py |
| `backend/app/services/watch_sources/CLAUDE.md` | 145 |  | services/watch_settings_service.py, core/constants.py, services/imohash_service.py, tasks/watch_source_tasks.py, services/watch_email_service.py, stitch/, tests/unit/test_watch_source_address_pinning.py |
| `backend/app/tasks/CLAUDE.md` | 400 | yes | services/transcription_retry.py, services/audit_index_retention.py, services/directory_sync_service.py, services/account_lifecycle_service.py, services/post_processing_status.py, bulk/, transcription/queue_consumers.py |
| `backend/app/tasks/transcription/CLAUDE.md` | 197 |  | legacy_task.py, background.py, services/voiceprint_extractor.py, services/transcription_retry.py |
| `backend/app/utils/CLAUDE.md` | 203 | yes | services/formatting_service.py, services/analytics_service.py, auth_decorators.py, services/transcription_service.py, hardware_detection.py, diarization_merge.py, nvml_monitor.py, services/imohash_service.py |
| `backend/tests/CLAUDE.md` | 388 | yes | onnx/conftest.py, runinfo.json |
| `backend/tests/e2e/CLAUDE.md` | 210 | yes | .testruns/, test-results/ |
| `backend/tests/eval/CLAUDE.md` | 103 |  | runinfo.json, runinfo.json |
| `backend/tests/fixtures/CLAUDE.md` | 205 | yes | - |

Total 7789 lines; target at most 5,200 for this tree (its share of the 9,000 total), every file at most 200.
