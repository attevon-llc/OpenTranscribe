"""Every write path is classified for the legal-hold freeze, and a guarded one still guards.

A legal hold freezes a file's content in its existing state
(the legal hold design notes): every content write refuses a held file
(``app/api/hold_refusal.refuse_if_frozen``, or a ``hold_guard`` predicate in a service) and every
background write skips a frozen one. This gate keeps a NEW write path from skipping that guard.

Two AST scanners, modelled on ``test_ws_event_quarantine_discipline.py``:

1. **Routes.** Every function under ``app/api/endpoints/**`` decorated with
   ``<...router>.{post,put,patch,delete}``.
2. **Celery tasks.** Every function decorated with ``<...>.task(`` under ``app/tasks/**`` and
   ``app/services/**``.

Each key (``"<path under app/>::<function>"``, never a line number) must sit in exactly one
table. A FREEZE-guarded entry names the CHAIN from the route or task to the function that calls
a guard: each link must call the next by name, and the last must call one of ``GUARD_CALLS``,
so a guard that is deleted, or a call that stops reaching it, fails here. A destroy-path entry
names the helper that guards it. Every exempt entry carries a written reason. A table entry
whose function no longer exists fails (stale).

Self-tested: an unguarded synthetic route must be reported, a guarded one must not, a stale
entry must be reported, and a chain whose middle link no longer calls the next must be
reported; without that, an empty result is indistinguishable from a clean tree.
"""

from __future__ import annotations

from typing import cast

import pytest
from fixtures.hold_freeze_task_tables import TASK_EXEMPT
from fixtures.hold_freeze_task_tables import TASK_FREEZE_GUARDED
from sqlalchemy.orm import Session

from tests.unit._hold_freeze_scanner import APP_ROOT
from tests.unit._hold_freeze_scanner import GUARD_PRIMITIVES
from tests.unit._hold_freeze_scanner import GUARD_WRAPPERS
from tests.unit._hold_freeze_scanner import HINT
from tests.unit._hold_freeze_scanner import app_index
from tests.unit._hold_freeze_scanner import build_index
from tests.unit._hold_freeze_scanner import chain_problems
from tests.unit._hold_freeze_scanner import classify
from tests.unit._hold_freeze_scanner import fn_name

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

_E = "api/endpoints/"


def _r(path: str) -> str:
    return _E + path


#: Route -> chain to the guard (a 1-tuple of the route itself when it calls the guard directly).
ROUTE_FREEZE_GUARDED: dict[str, tuple[str, ...]] = {
    # W1 transcript segment text/times.
    _r("files/__init__.py::update_transcript_segment"): (
        _r("files/crud.py::update_single_transcript_segment"),
    ),
    # W2 segment speaker reassignment.
    _r("transcripts/transcript_segments.py::update_segment_speaker"): (
        _r("transcripts/transcript_segments.py::update_segment_speaker"),
    ),
    # W3 speaker merge (either side held).
    _r("speakers/speakers_merge.py::merge_speakers"): (
        _r("speakers/speakers_merge.py::merge_speakers"),
    ),
    # W4, W5 speaker update / create.
    _r("speakers/speakers.py::update_speaker"): (_r("speakers/speakers.py::update_speaker"),),
    _r("speakers/speakers.py::create_speaker"): (_r("speakers/speakers.py::create_speaker"),),
    # W6, W7 verify / confirm gender.
    _r("speakers/speakers_suggestions.py::verify_speaker_identification"): (
        _r("speakers/speakers_suggestions.py::verify_speaker_identification"),
    ),
    _r("speakers/speakers_suggestions.py::confirm_speaker_gender"): (
        _r("speakers/speakers_suggestions.py::confirm_speaker_gender"),
    ),
    # W8 link a speaker to a profile.
    _r("speakers/speaker_profiles_matching.py::assign_speaker_to_profile"): (
        _r("speakers/speaker_profiles_matching.py::assign_speaker_to_profile"),
    ),
    # W8b answer a voiceprint-upgrade review (keep / accept / unlink / reembed a speaker).
    _r("voiceprint_upgrade/speaker_reviews.py::resolve_speaker_review"): (
        _r("voiceprint_upgrade/speaker_reviews.py::resolve_speaker_review"),
    ),
    # W9 every PUT /files/{uuid} field.
    _r("files/single_file.py::update_media_file_endpoint"): (
        _r("files/crud.py::update_media_file"),
    ),
    # W10-W12 summary generation and LLM speaker identification.
    # The checks run in a sync helper handed to run_in_threadpool (concurrency audit F5).
    _r("summaries/summarization.py::trigger_summarization"): (
        _r("summaries/summarization.py::_summarize_preconditions"),
    ),
    _r("summaries/summarization.py::identify_speakers"): (
        _r("summaries/summarization.py::_identify_speakers_preconditions"),
    ),
    _r("files/summary_status.py::retry_summary"): (
        _r("files/summary_status.py::_retry_preconditions"),
    ),
    # W13-W18 topics and auto-label.
    _r("summaries/topics.py::extract_topics"): (_r("summaries/topics.py::extract_topics"),),
    _r("summaries/topics.py::apply_topic_suggestions"): (
        _r("summaries/topics.py::apply_topic_suggestions"),
    ),
    _r("summaries/topics.py::dismiss_topic_suggestions"): (
        _r("summaries/topics.py::dismiss_topic_suggestions"),
    ),
    _r("summaries/topics.py::auto_label_single_file"): (
        _r("summaries/topics.py::auto_label_single_file"),
    ),
    _r("summaries/topics.py::batch_extract_topics"): (
        _r("summaries/topics.py::batch_extract_topics"),
    ),
    _r("summaries/topics.py::retroactive_auto_label"): (
        "tasks/tags/auto_labeling.py::retroactive_auto_label_task",
        "tasks/tags/auto_labeling.py::pending_suggestion_ids",
    ),
    # W19-W23 tags (``tag_files.attach`` / ``detach`` back the single-file routes and bulk rail).
    _r("tags/crud.py::add_tag_to_file"): (_r("tags/crud.py::add_tag_to_file"),),
    _r("tags/crud.py::remove_tag_from_file"): (_r("tags/crud.py::remove_tag_from_file"),),
    # Merge, rename-onto-a-name and promote all move associations through ``tag_fold.fold``.
    _r("tags/operations.py::merge_tags_endpoint"): (
        "services/tags/tag_operations.py::merge",
        "services/tags/tag_fold.py::fold",
        "services/tags/tag_fold.py::run",
        "services/tags/tag_fold.py::_move_associations",
    ),
    _r("tags/operations.py::delete_tags_endpoint"): ("services/tags/tag_operations.py::delete",),
    _r("tags/operations.py::promote_tags_endpoint"): (
        "services/tags/tag_operations.py::promote",
        "services/tags/tag_fold.py::fold",
        "services/tags/tag_fold.py::run",
        "services/tags/tag_fold.py::_move_associations",
    ),
    # A rename onto another tag's name with ``confirm_merge`` is a merge.
    _r("tags/operations.py::rename_tag_endpoint"): (
        "services/tags/tag_operations.py::rename",
        "services/tags/tag_operations.py::merge",
        "services/tags/tag_fold.py::fold",
        "services/tags/tag_fold.py::run",
        "services/tags/tag_fold.py::_move_associations",
    ),
    # W24-W26 collections.
    _r("media_collections/media_collections_membership.py::add_media_to_collection"): (
        _r("media_collections/media_collections_membership.py::add_media_to_collection"),
    ),
    _r("media_collections/media_collections_membership.py::remove_media_from_collection"): (
        _r("media_collections/media_collections_membership.py::remove_media_from_collection"),
    ),
    _r("media_collections/media_collections.py::delete_collection"): (
        _r("media_collections/media_collections.py::delete_collection"),
    ),
    # W27, W28 existing comments.
    _r("files/comments.py::update_comment"): (_r("files/comments.py::_refuse_if_comment_frozen"),),
    _r("files/comments.py::delete_comment"): (_r("files/comments.py::_refuse_if_comment_frozen"),),
    # W29-W32 and W50: every bulk verb that changes a file, through one gate.
    _r("files/bulk_actions.py::bulk_file_action"): (
        _r("files/bulk_actions.py::_process_single_file_action"),
        _r("files/bulk_action_handlers.py::bulk_hold_refusal"),
    ),
    # W33-W35 recover / retry.
    _r("files/management.py::recover_file"): (_r("files/management.py::recover_file"),),
    # A live session's recovery attaches the browser's backup and starts the batch pass.
    _r("live/live.py::recover_session"): (_r("live/live.py::_store_backup"),),
    _r("jobs/tasks_file_repair.py::retry_file_processing"): (
        _r("jobs/tasks_file_repair.py::retry_file_processing"),
    ),
    _r("files/user_files.py::retry_file_processing"): (
        _r("files/user_files.py::retry_file_processing"),
    ),
    # W36-W44 cross-file speaker operations: held rows are excluded or the call is refused.
    _r("speakers/speaker_profiles.py::update_speaker_profile"): (
        "services/speakers/speaker_profile_rename.py::apply_profile_name_to_speakers",
    ),
    _r("speakers/speaker_profiles.py::delete_speaker_profile"): (
        _r("speakers/speaker_profiles.py::delete_speaker_profile"),
    ),
    _r("speakers/speaker_profiles_attributes.py::confirm_profile_gender"): (
        "services/speakers/speaker_label_queries.py::set_gender_on_profile_speakers",
    ),
    _r("clustering/speaker_clusters.py::batch_verify"): (
        "services/clustering/verification.py::batch_verify_speakers",
    ),
    _r("clustering/speaker_clusters.py::unassign_speakers"): (
        "services/clustering/cluster_identity.py::unassign_speakers",
    ),
    _r("clustering/speaker_clusters.py::promote_cluster"): (
        "services/clustering/cluster_identity.py::promote_cluster_to_profile",
    ),
    _r("clustering/speaker_clusters.py::merge_clusters"): (
        "services/clustering/admin_ops.py::merge_clusters",
    ),
    _r("clustering/speaker_clusters.py::split_cluster"): (
        "services/clustering/admin_ops.py::split_cluster",
    ),
    # W45 the admin redaction reindex sweep.
    _r("redaction/redaction_settings.py::trigger_redaction_reindex"): (
        "tasks/redaction/redaction_task.py::redaction_reindex_all_task",
        "tasks/redaction/redaction_task.py::_dispatch_reindex",
    ),
    # W46-W49, W51: guarded before the freeze, now through the shared helper.
    _r("speakers/speakers.py::delete_speaker"): (_r("speakers/speakers.py::delete_speaker"),),
    _r("summaries/summarization.py::delete_summary"): (
        _r("summaries/summarization.py::delete_summary"),
    ),
    _r("files/__init__.py::reprocess_media_file"): (
        _r("files/reprocess.py::process_file_reprocess"),
    ),
    _r("files/management.py::retry_file_processing"): (
        _r("files/management.py::retry_file_processing"),
    ),
    _r("files/voiceprint_consent.py::set_file_voiceprint_consent"): (
        _r("files/voiceprint_consent.py::set_file_voiceprint_consent"),
    ),
}

#: W52, W53: a new comment on a held file is allowed and staged as ``content.hold.annotation``.
ROUTE_ALLOWED_ON_HELD: dict[str, tuple[str, ...]] = {
    _r("files/comments.py::create_comment_for_file_nested"): (
        _r("files/comments.py::_annotate_if_held"),
        "services/holds/content_hold_service.py::record_hold_annotation",
    ),
    _r("files/comments.py::create_comment_standalone"): (
        _r("files/comments.py::_annotate_if_held"),
        "services/holds/content_hold_service.py::record_hold_annotation",
    ),
}

_DESTROY = "a destroy path, refused for a held file before the freeze existed"
#: Destroy paths: (the helper that guards, reason).
ROUTE_DESTROY_GUARDED: dict[str, tuple[str, str]] = {
    _r("files/cancel_upload.py::cancel_upload"): (_r("files/crud.py::delete_media_file"), _DESTROY),
    _r("files/management.py::force_delete_file"): (
        _r("files/crud.py::delete_media_file"),
        _DESTROY,
    ),
    _r("files/trash.py::purge_file"): (_r("files/trash.py::purge_file"), _DESTROY),
    _r("files/trash.py::empty_trash"): ("services/trash/trash_purge.py::_due", _DESTROY),
    _r("erasure_receipt/erasure_receipts.py::admin_erase_file"): (
        "services/files/file_cleanup_service.py::_lock_and_recheck",
        _DESTROY + " (single-recording erasure is deferred while held, Art. 17(3)(e))",
    ),
    _r("erasure_receipt/erasure_receipts.py::org_erase_file"): (
        "services/files/file_cleanup_service.py::_lock_and_recheck",
        _DESTROY + " (single-recording erasure is deferred while held, Art. 17(3)(e))",
    ),
    _r("system/admin_maintenance.py::admin_erase_user"): (
        "services/privacy/gdpr_erasure_steps.py::_purge_files",
        _DESTROY + "; erasure defers held files and comments on them (Art. 17(3)(e))",
    ),
    _r("privacy/self_erasure.py::request_erasure"): (
        "services/privacy/gdpr_erasure_steps.py::_purge_files",
        _DESTROY + "; the scheduled erasure defers held files and comments on them",
    ),
    _r("privacy/org_admin_erasure.py::erase_org_member"): (
        "services/privacy/gdpr_erasure_steps.py::_delete_comments_deferring_held",
        _DESTROY + "; the scheduled member erasure defers held files and comments on them",
    ),
    _r("privacy/org_admin_erasure.py::erase_own_organization"): (
        "services/privacy/gdpr_erasure_steps.py::_purge_files",
        _DESTROY + "; an organization hold defers the organization erasure",
    ),
    _r("system/admin.py::delete_admin_user"): (
        "services/accounts/user_deletion_service.py::assert_no_held_files",
        _DESTROY + "; refused while the account owns or commented on a held file",
    ),
    _r("accounts/users_admin_edit.py::delete_user"): (
        "services/accounts/user_deletion_service.py::assert_no_held_files",
        _DESTROY + "; refused while the account owns or commented on a held file",
    ),
    _r("scim/users.py::delete_user"): (
        "services/accounts/user_deletion_service.py::assert_no_held_files",
        _DESTROY + "; refused while the account owns or commented on a held file",
    ),
    _r("privacy/privacy.py::purge_my_data"): (
        "services/privacy/purge_file_guard.py::unprotected_file_pred",
        _DESTROY + " (a privacy purge leaves held files' data in place)",
    ),
    _r("privacy/privacy.py::purge_instance_data"): (
        "services/privacy/purge_file_guard.py::unprotected_file_pred",
        _DESTROY + " (a privacy purge leaves held files' data in place)",
    ),
    _r("organizations/org_admin_policy.py::purge_org_data"): (
        "services/privacy/purge_file_guard.py::unprotected_file_pred",
        _DESTROY + " (a privacy purge leaves held files' data in place)",
    ),
    _r("privacy/speaker_profile_privacy.py::withdraw_profile_consent"): (
        "services/privacy/purge_file_guard.py::unprotected_file_pred",
        _DESTROY + " (a profile purge leaves held files' voiceprints in place)",
    ),
    _r("system/admin_settings.py::trigger_retention_run"): (
        "tasks/files/cleanup.py::retention_guard_pred",
        _DESTROY + " (retention never selects a held file)",
    ),
}

_SETTINGS = "settings or configuration: no file's content"
_AUTH = "authentication, session or identity: no file's content"
_ACCOUNTS = "account, group or role administration: no file's content"
_CHAT = "the caller's own chat threads, messages and projects: not a file's record"
_PROMPTS = "summary prompts and their sharing: no file's content"
_VOCAB = "custom vocabulary terms: no file's content"
_SUPPORT = "support-access grants: access, not content"
_HOLDS = "placing or releasing a hold or a takedown: the hold itself, not the file's content"
_UPLOAD = "creates a new file or upload session: there is no existing (held) file to change"
_DERIVED = (
    "regenerates a derived copy of the record (search index, embeddings, caches, analytics, "
    "waveform, export): allowed on a held file (plan §3.1)"
)
_EXPORT = "an export or download: reading a held file stays allowed (plan §3.1)"
_LABELS = (
    "renames, describes, shares or changes the visibility of a collection or tag: labels and "
    "access, not a file's record (plan §3.1)"
)
_VIEW = (
    "the caller's own per-user view preference (hide / unhide): not a content edit, never "
    "frozen (L5)"
)
_RESTORE = (
    "restores a file from the trash: visibility, not content; a held file in the trash stays "
    "restorable (1091 §4, plan §3.1)"
)
_IN_FLIGHT = (
    "acts only on a file still in its initial processing run (cancel, stuck-task recovery, "
    "status repair); a re-run it triggers goes through reset_file_for_retry, which refuses a "
    "held file"
)
_PROFILE = "a speaker profile or collection's own fields: no file's speaker is written"
_CLUSTER_GROUPING = (
    "cluster grouping only (label, description, cluster_id); no speaker name, profile link or "
    "verification of a held file is written (plan W40/W41, verified)"
)
_WATCH = "watch-source configuration and its tracking rows: not a media file's record"
_MIGRATION = "admin migration or maintenance control of derived data (embeddings, attributes)"
_ORPHANS = "data-integrity sweep of rows/objects with no live media file"
_NOTICE = "takedown notice records: the notice, not the file's content"
_ERASURE_CONTROL = "cancels or configures an erasure request: destroys nothing"
_RIGHTS_EXPORT = (
    "queues or links a privacy export (#1132): the worker only READS the person's data into an "
    "archive, and reading a held file stays allowed (plan §3.1); no file's record is written"
)
_RIGHTS_LOG = (
    "the data subject request log and its deadlines (#1132): request rows, not a file's content"
)

ROUTE_NOT_FILE_CONTENT: dict[str, str] = {
    **{
        _r(k): (
            "operates the voiceprint upgrade run (state and throttle of the run row); the run's "
            "own worker skips a held file's re-embed, nothing here writes a file's content"
        )
        for k in (
            "voiceprint_upgrade/voiceprint_upgrade.py::pause_upgrade",
            "voiceprint_upgrade/voiceprint_upgrade.py::resume_upgrade",
            "voiceprint_upgrade/voiceprint_upgrade.py::stop_upgrade",
            "voiceprint_upgrade/voiceprint_upgrade.py::set_upgrade_throttle",
        )
    },
    **{
        _r(k): _RIGHTS_EXPORT
        for k in (
            "privacy/privacy_rights.py::request_my_export",
            "privacy/privacy_rights.py::download_my_export",
            "privacy/privacy_rights.py::admin_export",
            "privacy/privacy_rights.py::org_export",
        )
    },
    **{
        _r(k): _RIGHTS_LOG
        for k in (
            "privacy/privacy_rights.py::create_my_request",
            "privacy/privacy_rights.py::cancel_my_request",
            "privacy/privacy_rights.py::admin_record_request",
            "privacy/privacy_rights.py::admin_patch_request",
            "privacy/privacy_rights.py::org_record_request",
            "privacy/privacy_rights.py::org_patch_request",
        )
    },
    _r("files/playback.py::hls_release"): (
        "ends one playback session and frees its engine slot; it writes no file content, "
        "storage object or row, so a legal hold has nothing to freeze"
    ),
    **{
        _r(k): _SETTINGS
        for k in (
            "audit/admin_audit_content_access.py::set_content_access_audit",
            "auth/admin_group_mappings.py::create_group_mapping",
            "auth/admin_group_mappings.py::update_group_mapping",
            "auth/admin_group_mappings.py::delete_group_mapping",
            "auth/admin_group_mappings.py::test_group_mapping",
            "llm/admin_llm_budget.py::update_llm_budget",
            "system/admin_maintenance.py::update_system_ai_summary_setting",
            "playback/admin_playback_settings.py::update_playback_settings",
            "system/admin_settings.py::update_retry_configuration",
            "system/admin_settings.py::update_garbage_cleanup_configuration",
            "system/admin_settings.py::update_retention_configuration",
            "system/admin_settings.py::update_cache_configuration",
            "system/admin_settings.py::add_media_source",
            "system/admin_settings.py::update_media_source",
            "system/admin_settings.py::delete_media_source",
            "system/admin_telemetry.py::set_telemetry_enabled",
            "system/alertmanager_webhook.py::alertmanager_webhook",
            "asr/asr_connection_tests.py::test_asr_connection",
            "asr/asr_connection_tests.py::test_saved_asr_config",
            "local_models/asr_local_model.py::set_active_local_model",
            "local_models/asr_local_model.py::dismiss_local_model_replacement_notice",
            "asr/asr_provider_policy.py::put_provider_policy",
            "asr/asr_settings.py::create_asr_config",
            "asr/asr_settings.py::update_asr_config",
            "asr/asr_settings.py::set_active_asr_config",
            "asr/asr_settings.py::delete_asr_config",
            "asr/asr_settings.py::clear_active_asr_config",
            "asr/asr_settings.py::delete_all_asr_configs",
            "auth/auth_config.py::update_config_category",
            "auth/auth_config.py::migrate_from_env",
            "auth/auth_config_connection_tests.py::test_auth_connection",
            "auth/auth_email_delivery.py::update_auth_mail_designation",
            "backup/backup_settings.py::update_backup_settings",
            "backup/backup_settings.py::test_s3_connection",
            "backup/backup_settings.py::run_backup_now",
            "chat/admin_settings.py::update_chat_admin_settings",
            "chat/user_settings.py::update_chat_user_settings",
            "chat/user_settings.py::reset_chat_user_settings",
            "diarization/diarization_settings.py::save_pyannote_credential",
            "diarization/diarization_settings.py::delete_pyannote_credential",
            "diarization/diarization_settings.py::test_pyannote_credential",
            "auth/directory_sync_settings.py::update_directory_sync_settings",
            "auth/directory_sync_settings.py::run_directory_sync_now",
            "engine_roles/engine_settings.py::update_engine_settings",
            "engine_roles/engine_settings.py::reset_engine_setting",
            "erasure_receipt/erasure_receipts.py::write_ignored_indices",
            "system/first_run_wizard.py::complete_first_run_wizard",
            "accounts/legal.py::acknowledge_legal_document",
            "accounts/legal_processing_gate.py::put_processing_gate_settings",
            "llm/llm_connection_tests.py::test_llm_connection",
            "llm/llm_connection_tests.py::test_active_configuration",
            "llm/llm_connection_tests.py::test_specific_configuration",
            "llm/llm_connection_tests.py::probe_reasoning_capability",
            "llm/llm_connection_tests.py::probe_context_window",
            "llm/llm_settings.py::create_user_llm_configuration",
            "llm/llm_settings.py::update_user_llm_configuration",
            "llm/llm_settings.py::set_active_configuration",
            "llm/llm_settings.py::delete_user_llm_configuration",
            "llm/llm_settings.py::delete_all_user_configurations",
            "llm/llm_status.py::test_llm_connection",
            "llm/llm_task_assignments.py::assign_task_connection",
            "local_models/local_models.py::start_local_model_install",
            "local_models/local_models.py::cancel_local_model_install",
            "local_models/local_models.py::accept_model_licence",
            "local_models/local_models.py::uninstall_local_model",
            "local_models/local_model_precision.py::set_local_model_precision",
            "backup/media_mirror_settings.py::update_mirror_settings",
            "backup/media_mirror_settings.py::test_mirror_s3_connection",
            "backup/media_mirror_settings.py::run_mirror_now",
            "media_sources/media_private_hosts.py::put_private_hosts",
            "organizations/org_admin_policy.py::patch_org_policy",
            "privacy/speaker_profile_privacy.py::put_profile_restriction",
            "privacy/privacy.py::put_my_privacy",
            "privacy/privacy.py::put_instance_privacy_policy",
            "privacy/privacy.py::apply_privacy_preset",
            "privacy/privacy.py::reverify_pending_purges",
            "privacy/privacy_consent.py::put_notice",
            "privacy/privacy_consent.py::delete_notice",
            "privacy/privacy_consent.py::grant_profile_consent_route",
            "redaction/redaction_settings.py::update_redaction_settings",
            "redaction/redaction_settings.py::reset_redaction_settings",
            "redaction/redaction_settings.py::update_redaction_policy",
            "search/search_chunking.py::update_chunking",
            "search/search_models.py::register_neural_model",
            "search/search_models.py::deploy_neural_model",
            "search/search_models.py::undeploy_neural_model",
            "search/search_spaces.py::set_allowed_models",
            "search/search_synonyms.py::put_synonyms",
            "privacy/self_erasure.py::put_self_erasure_settings",
            "transcription/transcription_defaults.py::put_transcription_defaults",
            "accounts/user_settings_ai_features.py::update_auto_label_settings",
            "accounts/user_settings_ai_features.py::update_ai_summary_setting",
            "accounts/user_settings_audio_extraction.py::update_audio_extraction_settings",
            "accounts/user_settings_download.py::update_download_settings",
            "accounts/user_settings_download.py::reset_download_settings",
            "accounts/user_settings_media_sources.py::create_media_source",
            "accounts/user_settings_media_sources.py::update_media_source",
            "accounts/user_settings_media_sources.py::delete_media_source",
            "accounts/user_settings_organization_context.py::update_organization_context",
            "accounts/user_settings_organization_context.py::reset_organization_context",
            "accounts/user_settings_organization_context.py::use_shared_organization_context",
            "accounts/user_settings_recording.py::update_recording_settings",
            "accounts/user_settings_recording.py::reset_recording_settings",
            "accounts/user_settings_speaker_attributes.py::update_speaker_attribute_settings",
            "accounts/user_settings_speaker_attributes.py::reset_speaker_attribute_settings",
            "accounts/user_settings_transcription.py::update_transcription_settings",
            "accounts/user_settings_transcription.py::reset_transcription_settings",
            "watch_sources/watch_sources_settings.py::test_multipart_regex",
            "watch_sources/watch_sources_settings.py::update_global_settings",
            "media_sources/youtube_settings.py::update_youtube_settings",
        )
    },
    **{
        _r(k): _AUTH
        for k in (
            "auth/demo_session.py::start_demo_session",
            "auth/email_verification.py::verify_email_endpoint",
            "auth/email_verification.py::resend_verification_endpoint",
            "auth/invitations.py::create_invitation_endpoint",
            "auth/invitations.py::revoke_invitation_endpoint",
            "auth/invitations.py::lookup_invitation_endpoint",
            "auth/invitations.py::accept_invitation_endpoint",
            "auth/login.py::login_for_access_token",
            "auth/methods.py::acknowledge_banner",
            "auth/mfa.py::setup_mfa",
            "auth/mfa.py::verify_mfa_setup",
            "auth/mfa.py::verify_mfa",
            "auth/mfa.py::disable_mfa",
            "auth/pki.py::pki_login",
            "auth/proxy.py::proxy_login",
            "auth/registration.py::register",
            "auth/registration.py::request_password_reset_endpoint",
            "auth/registration.py::confirm_password_reset_endpoint",
            "auth/saml.py::saml_acs",
            "auth/saml.py::saml_sls",
            "auth/sessions.py::refresh_access_token",
            "auth/sessions.py::logout",
            "auth/sessions.py::logout_all_sessions",
            "auth/admin_identity.py::admin_link_external_identity",
            "auth/admin_identity.py::admin_update_external_email",
            "auth/admin_identity.py::admin_reset_user_mfa",
            "scim/admin_scim_tokens.py::create_scim_token",
            "scim/admin_scim_tokens.py::revoke_scim_token",
            "accounts/admin_service_accounts.py::create_service_account",
            "accounts/admin_service_accounts.py::create_service_token",
            "accounts/admin_service_accounts.py::rotate_service_token",
            "accounts/admin_service_accounts.py::revoke_service_token",
        )
    },
    **{
        _r(k): _ACCOUNTS
        for k in (
            "system/admin.py::create_admin_user",
            "accounts/admin_accounts.py::admin_reset_user_password",
            "accounts/admin_accounts.py::admin_unlock_account",
            "accounts/admin_accounts.py::admin_reset_lockout_counter",
            "accounts/admin_accounts.py::admin_lock_account",
            "accounts/admin_accounts.py::admin_terminate_user_sessions",
            "accounts/admin_accounts.py::admin_change_user_role",
            "accounts/admin_approvals.py::approve_account",
            "accounts/admin_approvals.py::reject_account",
            "access/groups.py::create_group",
            "access/groups.py::update_group",
            "access/groups.py::delete_group",
            "access/groups.py::add_member",
            "access/groups.py::update_member_role",
            "access/groups.py::remove_member",
            "scim/groups.py::create_group",
            "scim/groups.py::replace_group",
            "scim/groups.py::patch_group",
            "scim/groups.py::delete_group",
            "scim/users.py::create_user",
            "scim/users.py::replace_user",
            "scim/users.py::patch_user",
            "accounts/users_admin_edit.py::update_user",
            "accounts/users_self_service.py::update_current_user",
        )
    },
    **{
        _r(k): _CHAT
        for k in (
            "chat/conversations.py::create_conversation",
            "chat/conversations.py::update_conversation",
            "chat/conversations.py::delete_conversation",
            "chat/messages.py::send_message",
            "chat/messages.py::regenerate",
            "chat/messages.py::edit_message",
            "chat/messages.py::cancel_message",
            "chat/messages.py::estimate_context",
            "chat/projects.py::create_project",
            "chat/projects.py::update_project",
            "chat/projects.py::delete_project",
        )
    },
    **{
        _r(k): _PROMPTS
        for k in (
            "summaries/prompts.py::create_prompt",
            "summaries/prompts.py::update_prompt",
            "summaries/prompts.py::delete_prompt",
            "summaries/prompts.py::clone_prompt",
            "summaries/prompts_active.py::set_active_prompt",
            "summaries/prompts_sharing.py::share_prompt",
        )
    },
    **{
        _r(k): _VOCAB
        for k in (
            "asr/custom_vocabulary.py::create_vocabulary_term",
            "asr/custom_vocabulary.py::update_vocabulary_term",
            "asr/custom_vocabulary.py::delete_all_user_vocabulary",
            "asr/custom_vocabulary.py::delete_vocabulary_term",
            "asr/custom_vocabulary.py::bulk_import_vocabulary",
        )
    },
    **{
        _r(k): _SUPPORT
        for k in (
            "access/support_access.py::create_grant",
            "access/support_access.py::create_break_glass_grant",
            "access/support_access.py::revoke_grant",
            "access/support_access.py::approve_org_grant",
            "access/support_access.py::deny_org_grant",
            "access/support_access.py::approve_my_workspace_grant",
            "access/support_access.py::deny_my_workspace_grant",
        )
    },
    **{
        _r(k): _HOLDS
        for k in (
            "holds/admin_holds.py::place_admin_hold",
            "holds/admin_holds.py::release_admin_hold",
            "holds/org_admin_holds.py::place_org_hold",
            "holds/org_admin_holds.py::release_org_hold",
            "takedown/admin_quarantine.py::quarantine_media_file",
            "takedown/admin_quarantine.py::release_media_file",
            "takedown/org_admin_takedown.py::quarantine_org_file",
            "takedown/org_admin_takedown.py::release_org_file",
        )
    },
    **{
        _r(k): _NOTICE
        for k in (
            "takedown/admin_takedown_notices.py::create_takedown_notice",
            "takedown/admin_takedown_notices.py::update_takedown_notice_file",
            "takedown/admin_takedown_notices.py::notify_takedown_notice",
        )
    },
    **{
        _r(k): _UPLOAD
        for k in (
            "files/__init__.py::upload_media_file",
            "files/complete_upload.py::complete_upload",
            "files/multipart.py::sign_upload_parts",
            "files/prepare_upload.py::prepare_upload",
            "files/url_processing.py::process_media_url",
            # An imported transcript is a new file; the processing gate runs before it is staged.
            "transcript_import/imports.py::import_transcript",
            # A live session creates its own new recording; a fresh token touches no file.
            "live/live.py::create_session",
            "live/live.py::reissue_token",
        )
    },
    **{
        _r(k): _DERIVED
        for k in (
            "files/__init__.py::clear_video_cache",
            "files/__init__.py::refresh_analytics",
            "files/waveform.py::generate_waveform_for_file",
            "files/waveform.py::generate_waveforms_for_files",
            # Queues stored playback renders of the unchanged originals (a derived copy, like the
            # waveform); the original object and the file's record are never rewritten.
            "playback/admin_playback_settings.py::start_pre_render_backfill",
            "search/search_index_health.py::repair_indices",
            "search/search_reindex.py::trigger_reindex",
            "search/search_reindex.py::stop_reindex",
            "search/search_reindex.py::trigger_reembed_degraded",
            "search/search_rebuild.py::start_rebuild",
            "search/search_rebuild.py::cancel_rebuild",
            "search/search_rebuild.py::rollback_rebuild",
            "search/search_rebuild.py::finish_rebuild",
            # A tenant move re-embeds the tenant's files from Postgres into another space and, when
            # its retention window ends, deletes the previous space's search documents. Both sides
            # are derived copies: no held file's record changes, and the move copies a held file
            # like any other so it stays searchable.
            "search/org_admin_search_model.py::start_search_model_move",
            "search/org_admin_search_model.py::rollback_search_model_move",
            "search/org_admin_search_model.py::cancel_search_model_move",
            "search/search_spaces.py::move_personal_scope",
            "search/search_spaces.py::rollback_space_run",
            "search/search_spaces.py::cancel_space_run",
            "system/admin_settings.py::clear_cache_now",
            "system/admin_maintenance.py::repair_profile_embeddings",
            "system/admin_maintenance.py::start_imohash_recompute",
            "speakers/speakers_debug.py::cleanup_orphaned_embeddings",
            "clustering/speaker_clusters.py::trigger_recluster",
            "clustering/speaker_clusters.py::analyze_outliers",
        )
    },
    **{
        _r(k): _EXPORT
        for k in (
            "files/media_delivery.py::prepare_download",
            "files/playback.py::open_playback_session",
            "files/subtitles.py::prepare_bulk_export",
            "files/transcript_document_export.py::request_document_export",
        )
    },
    **{
        _r(k): _LABELS
        for k in (
            "media_collections/media_collections.py::create_collection",
            "media_collections/media_collections.py::update_collection",
            "media_collections/media_collections.py::set_collection_visibility",
            "media_collections/media_collections_shares.py::create_collection_share",
            "media_collections/media_collections_shares.py::update_collection_share",
            "media_collections/media_collections_shares.py::delete_collection_share",
            "tags/crud.py::create_tag",
            "tags/sharing.py::create_tag_share",
            "tags/sharing.py::revoke_tag_share",
        )
    },
    _r("tags/crud.py::cleanup_unused_tags"): (
        "deletes tags no file carries: an unused tag has no file link, so no held file changes"
    ),
    _r("files/hidden.py::hide_file"): _VIEW,
    _r("files/hidden.py::unhide_file"): _VIEW,
    _r("files/trash.py::restore_file"): _RESTORE,
    **{
        _r(k): _IN_FLIGHT
        for k in (
            "files/management.py::cancel_file_processing",
            "files/management.py::recover_stuck_files_bulk",
            "jobs/tasks_file_repair.py::fix_inconsistent_file",
            "jobs/tasks_file_repair.py::fix_all_inconsistent_files",
            "jobs/tasks_recovery.py::recover_all_stuck_tasks",
            "jobs/tasks_recovery.py::trigger_startup_recovery",
            "jobs/tasks_recovery.py::trigger_all_user_file_recovery",
            "jobs/tasks_recovery.py::trigger_user_file_recovery",
            "jobs/tasks_recovery.py::recover_task",
            "files/user_files.py::request_user_recovery",
        )
    },
    **{
        _r(k): _PROFILE
        for k in (
            "speakers/speaker_profiles.py::create_speaker_profile",
            "speakers/speaker_profiles_attributes.py::upload_profile_avatar",
            "speakers/speaker_profiles_attributes.py::delete_profile_avatar",
            "speakers/speaker_profiles_collections.py::create_speaker_collection",
        )
    },
    _r("clustering/speaker_clusters.py::update_cluster"): _CLUSTER_GROUPING,
    _r("clustering/speaker_clusters.py::delete_cluster"): _CLUSTER_GROUPING,
    **{
        _r(k): _WATCH
        for k in (
            "watch_sources/watch_sources.py::create_watch_source",
            "watch_sources/watch_sources.py::update_watch_source",
            "watch_sources/watch_sources.py::delete_watch_source",
            "watch_sources/watch_sources.py::test_watch_source",
            "watch_sources/watch_sources.py::scan_watch_source",
            "watch_sources/watch_sources_email_configs.py::create_email_config",
            "watch_sources/watch_sources_email_configs.py::update_email_config",
            "watch_sources/watch_sources_email_configs.py::delete_email_config",
            "watch_sources/watch_sources_email_configs.py::test_email_config",
            "watch_sources/watch_sources_email_links.py::link_email_config",
            "watch_sources/watch_sources_email_links.py::unlink_email_config",
            "watch_sources/watch_sources_files.py::delete_source_file",
            "watch_sources/watch_sources_files.py::bulk_delete_source_files",
            "watch_sources/watch_sources_files.py::retry_source_files",
        )
    },
    **{
        _r(k): _MIGRATION
        for k in (
            "system/admin_maintenance.py::start_media_duration_backfill",
            "embeddings/embedding_migration.py::stop_migration",
            "embeddings/embedding_migration.py::finalize_migration",
            "embeddings/embedding_migration.py::clear_progress",
            "embeddings/embedding_migration.py::force_complete_migration",
            "embeddings/speaker_attribute_migration.py::start_attribute_migration",
            "embeddings/speaker_attribute_migration.py::stop_attribute_migration",
            "embeddings/speaker_attribute_migration.py::clear_attribute_progress",
        )
    },
    _r("system/admin_maintenance.py::start_data_integrity_check"): _ORPHANS,
    _r("storage/admin_storage_integrity.py::start_storage_orphan_sweep"): _ORPHANS,
    _r("organizations/admin_removed_members.py::restore_removed_member"): _ERASURE_CONTROL,
    _r("privacy/org_admin_erasure.py::cancel_scheduled_erasure"): _ERASURE_CONTROL,
    _r("organizations/org_admin_ownership.py::transfer_ownership"): (
        "hands the organization's owner role to another admin: writes the organization row only"
    ),
    _r("privacy/self_erasure.py::cancel_erasure"): _ERASURE_CONTROL,
}


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def test_every_write_route_is_classified_and_guarded():
    index = app_index()
    assert len(index.routes) > 300, f"the route scan found only {len(index.routes)} routes"
    problems = classify(
        index.routes,
        index,
        guarded=ROUTE_FREEZE_GUARDED,
        exempt=ROUTE_NOT_FILE_CONTENT,
        helper_guarded=ROUTE_DESTROY_GUARDED,
        annotated=ROUTE_ALLOWED_ON_HELD,
    )
    assert not problems, "\n".join(problems)


def test_every_celery_task_is_classified_and_guarded():
    """The task tables live in ``fixtures/hold_freeze_task_tables.py``."""
    index = app_index()
    assert len(index.tasks) > 100, f"the task scan found only {len(index.tasks)} tasks"
    problems = classify(index.tasks, index, guarded=TASK_FREEZE_GUARDED, exempt=TASK_EXEMPT)
    assert not problems, "\n".join(problems)


#: Operator CLIs under ``app/scripts`` that write file content. They are not decorated, so no
#: scanner can find them: each is pinned here by hand, as a chain to the guard like a route's.
#: Each skips a held or quarantined file and counts it.
CLI_FREEZE_GUARDED: dict[str, tuple[str, ...]] = {
    # Clearing a v449 stamp can change what a held file's label shows.
    "scripts/reverify_identity_sources.py::main": (
        "services/privacy/identity_reverify.py::reverify_identity_sources",
        "services/privacy/identity_reverify.py::_clear",
        "services/privacy/identity_reverify.py::_on_unprotected_file",
        "services/privacy/purge_file_guard.py::unprotected_file_pred",
    ),
    # Repoints a file's storage_path and clears its playback_path.
    "scripts/split_shared_storage_paths.py::main": (
        "scripts/split_shared_storage_paths.py::split_shared_storage_paths",
        "services/privacy/purge_file_guard.py::unprotected_file_pred",
    ),
    # Writes match records and name suggestions onto existing speakers.
    "scripts/batch_speaker_matching.py::batch_process_speaker_matches": (
        "scripts/batch_speaker_matching.py::still_unprotected",
        "scripts/batch_speaker_matching.py::_on_unprotected_file",
        "services/privacy/purge_file_guard.py::unprotected_file_pred",
    ),
    # A re-run rewrites an injected file's row and segments. Its --purge goes through
    # purge_media_file, which refuses a held file like every destroy.
    "scripts/corpus_injection/__main__.py::main": (
        "scripts/corpus_injection/injector.py::inject_meeting",
        "scripts/corpus_injection/injector.py::_is_protected",
        "services/privacy/purge_file_guard.py::protected_file_pred",
    ),
}

_CLI_READS_ONLY = (
    "measures, probes or checks and prints (or writes a local output file): no row or object of "
    "any file is written"
)

#: Every other CLI module under ``app/scripts`` (keyed by module: some have no ``main``), with
#: why it cannot change a held or quarantined file.
CLI_EXEMPT: dict[str, str] = {
    **{
        f"scripts/{name}.py": _CLI_READS_ONLY
        for name in (
            "assert_inert",
            "benchmark_redaction",
            "build_password_blocklist",
            # Calls each engine role on its own fixture clip (staged on scratch, removed after).
            "engine_role_probe",
            "fetch_backup",
        )
    },
    "scripts/backfill_tenant_stamps.py": (
        "stamps organization_id on speaker_profile, speaker_collection and custom_vocabulary rows "
        "and on organization profiles' voiceprint documents: a profile's or collection's own "
        "tenant, no file's speaker, segment or object (like tenant_backfill_task)"
    ),
    "scripts/sweep_orphan_voiceprints.py": (
        "writes no Postgres row; deletes only speaker-index documents with no speaker, profile or "
        "cluster row, re-checked just before the delete. A held file's speakers have rows, so "
        "their documents are never candidates"
    ),
    "scripts/reingest_minio.py": (
        "registers new media_file rows for objects no row references; an object already "
        "referenced is skipped, so no existing (held) file is changed"
    ),
    "scripts/verify_redaction.py": (
        "seeds its own synthetic file, scans and deletes that file only"
    ),
    "scripts/demo_seed/__main__.py": (
        "imports into a database scripts/demo/demo-reset.sh has just emptied (down -v), so there "
        "is no existing file to change; its rows come from inject_meeting, which leaves a "
        "protected file alone"
    ),
    "scripts/scale_dataset/__main__.py": (
        "seeds synthetic rows into a database declared isolated (--fresh / --throwaway-db) and "
        "refuses the dev stack's; it writes only rows it generates"
    ),
}


def _cli_entry_modules() -> set[str]:
    """``scripts/...`` modules under ``app/`` that run as a program (``__main__`` guard)."""
    return {
        p.relative_to(APP_ROOT).as_posix()
        for p in (APP_ROOT / "scripts").rglob("*.py")
        if 'if __name__ == "__main__"' in p.read_text(encoding="utf-8")
    }


def test_every_operator_cli_is_classified_for_the_freeze():
    entries = _cli_entry_modules()
    assert "scripts/reverify_identity_sources.py" in entries, "the CLI scan found nothing"
    guarded = {key.partition("::")[0] for key in CLI_FREEZE_GUARDED}
    assert not guarded & set(CLI_EXEMPT), "a CLI is both guarded and exempt"
    assert all(reason.strip() for reason in CLI_EXEMPT.values())
    unclassified = sorted(entries - guarded - set(CLI_EXEMPT))
    assert not unclassified, f"unclassified CLI {unclassified}; {HINT}"
    stale = sorted((guarded | set(CLI_EXEMPT)) - entries)
    assert not stale, f"stale CLI entry {stale}, no such program"


def test_each_pinned_operator_cli_still_reaches_a_hold_guard():
    index = app_index()
    problems = [
        problem
        for key, chain in CLI_FREEZE_GUARDED.items()
        for problem in chain_problems(index, key, chain)
    ]
    assert not problems, "\n".join(problems)


def test_each_guard_wrapper_reaches_a_hold_guard_primitive():
    index = app_index()
    assert GUARD_WRAPPERS, "no guard wrapper is pinned, so this test checks nothing"
    for name, key in GUARD_WRAPPERS.items():
        assert fn_name(key) == name, key
        assert key in index.calls, f"{key} does not exist"
        reached = index.calls[key] & (GUARD_PRIMITIVES | frozenset(GUARD_WRAPPERS))
        assert reached, f"{key} no longer calls a hold_guard primitive"


def test_the_freeze_action_vocabulary_is_pinned():
    """``content.hold.refused`` actions are a closed set; the first four predate the freeze."""
    from app.services.holds.hold_guard import FREEZE_ACTIONS

    assert FREEZE_ACTIONS[:4] == ("delete", "cancel_upload", "summary_delete", "speaker_delete")
    assert len(set(FREEZE_ACTIONS)) == len(FREEZE_ACTIONS)
    assert set(FREEZE_ACTIONS) >= {
        "segment_edit",
        "segment_speaker",
        "speaker_merge",
        "speaker_create",
        "speaker_update",
        "speaker_link",
        "speaker_verify",
        "speaker_gender",
        "file_update",
        "summary_generate",
        "identify_speakers",
        "topic_extract",
        "topic_apply",
        "topic_dismiss",
        "auto_label",
        "redaction_rescan",
        "tag_add",
        "tag_remove",
        "tag_merge",
        "tag_delete",
        "collection_add",
        "remove_from_collection",
        "delete_collection",
        "comment_edit",
        "comment_delete",
        "reprocess",
        "retry",
        "recover",
        "profile_delete",
    }


def test_an_unknown_refusal_action_is_a_programming_error():
    from app.api.hold_refusal import refuse_if_frozen

    with pytest.raises(ValueError, match="FREEZE_ACTIONS"):
        # The session is never touched: the unknown action is rejected before any lookup.
        refuse_if_frozen(cast("Session", None), [], actor=None, action="not_an_action")


# ---------------------------------------------------------------------------
# Self-test: the scanner must fire, and must stay clean
# ---------------------------------------------------------------------------

_SYNTHETIC = {
    "api/endpoints/fake.py": (
        "from fastapi import APIRouter\n"
        "router = APIRouter()\n"
        "@router.put('/{uuid}')\n"
        "def edit_unguarded(uuid):\n"
        "    return write(uuid)\n"
        "@router.put('/{uuid}/guarded')\n"
        "def edit_guarded(db, uuid):\n"
        "    refuse_if_frozen(db, 1, actor=None, action='file_update')\n"
        "@router.post('/{uuid}/via-helper')\n"
        "def edit_via_helper(db, uuid):\n"
        "    return helper(db, uuid)\n"
        "def helper(db, uuid):\n"
        "    return inner(db, uuid)\n"
        "def inner(db, uuid):\n"
        "    assert_content_mutable(db, [uuid])\n"
        "@router.get('/{uuid}')\n"
        "def a_read(uuid):\n"
        "    return uuid\n"
    ),
}
_GUARDED = "api/endpoints/fake.py::edit_guarded"
_UNGUARDED = "api/endpoints/fake.py::edit_unguarded"
_VIA = "api/endpoints/fake.py::edit_via_helper"
_HELPER = "api/endpoints/fake.py::helper"
_INNER = "api/endpoints/fake.py::inner"


def test_selftest_an_unguarded_route_is_reported():
    index = build_index(_SYNTHETIC)
    assert index.routes == {_GUARDED, _UNGUARDED, _VIA}, "a GET must not be scanned"
    problems = classify(
        index.routes, index, guarded={_GUARDED: (_GUARDED,), _VIA: (_HELPER, _INNER)}, exempt={}
    )
    assert problems == [f"{_UNGUARDED}: unclassified; {HINT}"]


def test_selftest_a_route_classified_guarded_that_calls_no_guard_is_reported():
    index = build_index(_SYNTHETIC)
    problems = classify(
        index.routes,
        index,
        guarded={_GUARDED: (_GUARDED,), _UNGUARDED: (_UNGUARDED,), _VIA: (_HELPER, _INNER)},
        exempt={},
    )
    assert len(problems) == 1 and "calls no hold guard" in problems[0], problems


def test_selftest_a_broken_chain_is_reported():
    """The helper exists and guards, but the route does not reach it through ``helper``."""
    index = build_index(_SYNTHETIC)
    problems = classify(
        index.routes,
        index,
        guarded={_GUARDED: (_GUARDED,), _VIA: (_INNER,)},
        exempt={_UNGUARDED: "a reason"},
    )
    assert problems == [f"{_VIA}: {_VIA} no longer calls inner"], problems


def test_selftest_a_stale_entry_is_reported():
    index = build_index(_SYNTHETIC)
    gone = "api/endpoints/fake.py::removed_route"
    problems = classify(
        index.routes,
        index,
        guarded={_GUARDED: (_GUARDED,), _VIA: (_HELPER, _INNER)},
        exempt={_UNGUARDED: "a reason", gone: "a reason"},
    )
    assert problems == [f"{gone}: stale exempt entry, no such write path"], problems


def test_selftest_a_clean_tree_is_clean():
    index = build_index(_SYNTHETIC)
    problems = classify(
        index.routes,
        index,
        guarded={_GUARDED: (_GUARDED,), _VIA: (_HELPER, _INNER)},
        exempt={_UNGUARDED: "a reason"},
    )
    assert problems == []


def test_selftest_a_task_is_found_and_a_dispatch_counts_as_a_call():
    source = {
        "tasks/fake.py": (
            "@celery_app.task(name='x')\n"
            "def outer():\n"
            "    inner_task.delay(1)\n"
            "@celery_app.task(name='y')\n"
            "def inner_task(file_id):\n"
            "    if file_is_frozen(file_id=file_id):\n"
            "        return None\n"
        )
    }
    index = build_index(source)
    assert index.tasks == {"tasks/fake.py::outer", "tasks/fake.py::inner_task"}
    problems = classify(
        index.tasks,
        index,
        guarded={
            "tasks/fake.py::outer": ("tasks/fake.py::inner_task",),
            "tasks/fake.py::inner_task": ("tasks/fake.py::inner_task",),
        },
        exempt={},
    )
    assert problems == []
