"""Every migration revision follows its parent on a single head and names no vendor.

One parametrized module in place of the same two checks pasted into each
``test_vNNN_migration_consistency.py`` (parametrize:
https://docs.pytest.org/en/stable/how-to/parametrize.html). A new revision's own file keeps only
what is specific to that revision; add its ``(revision, down_revision)`` pair here.
"""

from __future__ import annotations

import re

import pytest

from tests.unit.support._migration_detection import assert_follows_with_single_head
from tests.unit.support._migration_scratch import revision_path

CHAIN = [
    ("v457_audit_guard_followups", "v456_unique_object_keys"),
    ("v458_speaker_machine_identity_index", "v457_audit_guard_followups"),
    ("v459_add_audit_outbox", "v458_speaker_machine_identity_index"),
    ("v461_add_privacy_purge_pending", "v460_add_llm_token_budget"),
    ("v462_add_speaker_identity_event", "v461_add_privacy_purge_pending"),
    ("v463_add_media_file_trash", "v462_add_speaker_identity_event"),
    ("v464_generalise_erasure_grace_index", "v463_add_media_file_trash"),
    ("v465_add_user_hidden_media", "v464_generalise_erasure_grace_index"),
    ("v467_add_content_hold_authority", "v465_add_user_hidden_media"),
    ("v468_add_organization_owner", "v467_add_content_hold_authority"),
    ("v469_add_media_file_audio_streams", "v468_add_organization_owner"),
    ("v470_add_requested_source_language", "v469_add_media_file_audio_streams"),
    ("v471_add_owner_since", "v470_add_requested_source_language"),
    ("v472_add_audit_outbox_line_written", "v471_add_owner_since"),
    ("v473_add_service_tokens", "v472_add_audit_outbox_line_written"),
    ("v474_add_chat_message_source", "v473_add_service_tokens"),
    ("v475_add_search_index_run", "v474_add_chat_message_source"),
    ("v476_add_search_embedding_spaces", "v475_add_search_index_run"),
    ("v477_add_search_tenant_move_runs", "v476_add_search_embedding_spaces"),
    ("v478_add_pipeline_stage_record", "v477_add_search_tenant_move_runs"),
    ("v479_add_voiceprint_upgrade", "v478_add_pipeline_stage_record"),
    ("v480_add_live_sessions", "v479_add_voiceprint_upgrade"),
    ("v481_add_model_licence_acceptance", "v480_add_live_sessions"),
    ("v483_drop_speaker_count_inputs", "v482_add_media_playback_profile"),
    ("v484_add_media_file_asr_task", "v483_drop_speaker_count_inputs"),
    ("v486_drop_removed_feature_leftovers", "v484_add_media_file_asr_task"),
    ("v490_add_llm_task_assignment", "v486_drop_removed_feature_leftovers"),
    ("v491_add_llm_connection_health", "v490_add_llm_task_assignment"),
    ("v492_add_usage_event_llm_config", "v491_add_llm_connection_health"),
    ("v493_add_summary_prompt_template_fields", "v492_add_usage_event_llm_config"),
    ("v494_add_media_file_source_kind", "v493_add_summary_prompt_template_fields"),
    ("v495_add_llm_connection_is_enabled", "v494_add_media_file_source_kind"),
    ("v496_replace_unserved_local_models", "v495_add_llm_connection_is_enabled"),
    ("v497_seed_search_chunk_settings", "v496_replace_unserved_local_models"),
    ("v498_add_voiceprint_consent_record", "v497_seed_search_chunk_settings"),
    ("v500_add_pg_trgm_extension", "v499_add_data_subject_request_and_export"),
    ("v501_drop_redundant_media_file_indexes", "v500_add_pg_trgm_extension"),
    ("v502_lowercase_user_emails", "v501_drop_redundant_media_file_indexes"),
    ("v503_settings_registry", "v502_lowercase_user_emails"),
    ("v504_public_ids_and_list_paging", "v523_erasure_ledger_complete_indexes"),
    ("v505_drop_model_licence_acceptance_recent_index", "v503_settings_registry"),
]

VENDOR_NEUTRAL = [
    "v442_add_media_file_takedown_origin",
    "v443_add_takedown_notice_tables",
    "v444_add_takedown_notification",
    "v445_add_organization_policy",
    "v446_add_collection_visibility",
    "v447_add_content_hold",
    "v448_task_one_active_row_per_file_step",
    "v449_add_speaker_identity_source",
    "v450_legal_acceptance_context_and_profile_interaction",
    "v451_legal_acceptance_survives_user_deletion",
    "v453_audit_row_immutability",
    "v454_add_media_file_voiceprint_consent",
    "v457_audit_guard_followups",
    "v458_speaker_machine_identity_index",
    "v459_add_audit_outbox",
    "v461_add_privacy_purge_pending",
    "v462_add_speaker_identity_event",
    "v463_add_media_file_trash",
    "v464_generalise_erasure_grace_index",
    "v465_add_user_hidden_media",
    "v467_add_content_hold_authority",
    "v468_add_organization_owner",
]


@pytest.mark.parametrize(("revision", "down_revision"), CHAIN, ids=[c[0] for c in CHAIN])
def test_revision_chain_has_one_head(revision, down_revision):
    assert_follows_with_single_head(revision, down_revision)


@pytest.mark.parametrize("revision", VENDOR_NEUTRAL)
def test_vendor_neutral(revision):
    assert not re.search(r"clerk|stripe", revision_path(revision).read_text(), re.IGNORECASE)
