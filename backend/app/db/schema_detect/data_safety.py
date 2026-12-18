"""Schema detection, v463 onward: the data-safety cluster (trash, hide, scheduled erasure, holds), v469's audio tracks, v472's outbox flag, v473's service tokens, v474's chat provenance, v475's search-index run record, v476's embedding spaces, v477's tenant-move runs, v478's pipeline stage records, v479's voiceprint upgrade, v480's live sessions, v481's model licence acceptances, v482's playback profile, v483's removal of the speaker-count inputs, v484's recorded ASR task, v486's removal of the CPU-Whisper cold-start column and the stored Hugging Face token, and v490-v492's per-task LLM assignment, connection health and per-connection usage, v493's note-template columns, v494's media file origin, v495's connection enabled flag v496's record of the local-model choices it replaced and v497's chunk-size settings.

v461 closed the governance era (``governance.py``); this era builds on its top rung
(``governance.matches_v462``). ``probe()`` issues this era's queries after every older era's;
``ARMS`` is this era's slice of the newest-first ladder (``ladder.py``), and its first arm is the
top of it.

A rung requires every earlier probe of this era except an index the runner builds concurrently
after the upgrade: v463's ``ix_media_file_trash_due`` and v467's ``ix_content_hold_platform_active``
are not probes at all; their detection keys on a CHECK the revision itself creates last.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.db.schema_detect.governance import matches_v462
from app.db.schema_detect.governance import revision_module

if TYPE_CHECKING:
    from app.db.schema_detect.catalog import Catalog
    from app.db.schema_detect.ladder import Arm
    from app.db.schema_detect.ladder import SchemaFacts


@dataclass(frozen=True)
class DataSafetyFacts:
    """Probe answers for v463 onward."""

    has_media_file_trash: bool
    has_erasure_grace_subject_index: bool
    has_user_hidden_media: bool
    has_content_hold_authority: bool
    has_organization_owner: bool
    has_media_file_audio_streams: bool
    has_requested_source_language: bool
    has_owner_since: bool
    has_audit_outbox_line_written: bool
    has_service_token: bool
    has_chat_message_source: bool
    has_search_index_run: bool
    has_search_embedding_spaces: bool
    has_search_tenant_move_runs: bool
    has_pipeline_stage_record: bool
    has_voiceprint_upgrade_tables: bool
    has_speaker_profile_voice_state: bool
    has_live_sessions: bool
    has_model_licence_acceptance: bool
    has_media_playback_profile: bool
    has_speaker_count_inputs: bool
    has_media_file_asr_task: bool
    has_removed_feature_leftovers: bool
    has_llm_task_assignment: bool
    has_llm_connection_health: bool
    has_usage_event_llm_config: bool
    has_summary_prompt_template_fields: bool
    has_media_file_source_kind: bool
    has_llm_connection_is_enabled: bool
    has_unserved_model_replacement_record: bool
    has_search_chunk_settings: bool


def _has_speaker_count_inputs(cat: Catalog, tables: list[str]) -> bool:
    """Whether any column or saved setting v483 removes is still there."""
    has_file_columns = cat.has_column("media_file", "requested_min_speakers")
    has_source_columns = cat.has_column("watch_source", "min_speakers")
    has_rows = "user_setting" in tables and cat.has_row(
        revision_module("v483_drop_speaker_count_inputs").DETECT_SQL
    )
    return has_file_columns or has_source_columns or has_rows


def _has_removed_feature_leftovers(cat: Catalog, tables: list[str]) -> bool:
    """Whether the column or the stored token v486 removes is still there."""
    has_column = cat.has_column("file_pipeline_timing", "cpu_transcribe_worker_cold")
    has_token = "system_settings" in tables and cat.has_setting(
        "transcription.hf_access_token_encrypted"
    )
    return has_column or has_token


def probe(cat: Catalog, tables: list[str]) -> DataSafetyFacts:
    """Ask this era's questions of *cat*, in ladder order."""
    return DataSafetyFacts(
        # v463: the trash state on media_file (issue #1101). Keyed on the all-or-nothing CHECK,
        # the last thing the revision creates.
        has_media_file_trash=cat.has_constraint("ck_media_file_trash_state"),
        # v464: one open scheduled erasure per subject (issue #1105). Keyed on the index it
        # creates; v455's probe accepts it too, because v464 drops v455's index.
        has_erasure_grace_subject_index=cat.has_index(
            "uq_erasure_ledger_open_grace_subject", table="erasure_ledger"
        ),
        # v465: per-user hide of media files (issue #1102). Keyed on the primary key the
        # CREATE TABLE names; a catalog probe, so a database without the table answers False.
        has_user_hidden_media=cat.has_constraint("pk_user_hidden_media"),
        # v467: who placed a content hold (organization or platform). Keyed on the CHECK the
        # revision creates last; v467's partial index is built after the upgrade, never probed.
        has_content_hold_authority=cat.has_constraint("ck_content_hold_authority_org"),
        # v468: the organization's owner. Keyed on the FK the revision creates last.
        has_organization_owner=cat.has_constraint("fk_organization_owner_user"),
        # v469: the audio tracks of a media file and the chosen one (issue #1263). Keyed on the
        # CHECK the revision creates last.
        has_media_file_audio_streams=cat.has_constraint("ck_media_file_audio_stream_index"),
        # v470: the language forced for one run (issue #1263). Keyed on its CHECK.
        has_requested_source_language=cat.has_constraint("ck_media_file_requested_source_language"),
        # v471: when a transferred row's current owner got it. Keyed on the column the
        # revision adds last.
        has_owner_since=cat.has_column("user_group", "owner_since"),
        # v472: whether an outbox row's audit line is already written. Keyed on the column.
        has_audit_outbox_line_written=cat.has_column("audit_outbox", "line_written"),
        # v473: service accounts and their tokens (issue #1393). Keyed on the lifetime CHECK
        # the revision creates with the table, its last object.
        has_service_token=cat.has_constraint("ck_service_token_lifetime"),
        # v474: which recordings a chat answer drew on (issue #1213). Keyed on the CHECK the
        # revision creates last.
        has_chat_message_source=cat.has_constraint("ck_chat_message_source_state"),
        # v475: the durable search-index rebuild record (issue #1232). Keyed on the state
        # CHECK, the last constraint the CREATE TABLE names.
        has_search_index_run=cat.has_constraint("ck_search_index_run_state"),
        # v476: vector spaces and per-tenant assignment (issue #978). Keyed on the last
        # constraint the revision creates, the run table's target-space FK.
        has_search_embedding_spaces=cat.has_constraint("fk_search_index_run_target_space"),
        # v477: a tenant move's per-tenant rollback window (issue #978). Keyed on the last
        # constraint the revision creates, the move's source-space CHECK.
        has_search_tenant_move_runs=cat.has_constraint("ck_search_index_run_move_source"),
        # v478: one record per pipeline stage run (issue #1171). Keyed on the last constraint
        # the revision creates.
        has_pipeline_stage_record=cat.has_constraint("ck_pipeline_stage_record_values"),
        # v479: the voiceprint upgrade's run, item and review tables (Wave E) and a profile's
        # voice state. Keyed on the last constraint of the table block and on the column's CHECK,
        # the last object the revision creates.
        has_voiceprint_upgrade_tables=cat.has_constraint("ck_speaker_identity_review_resolution"),
        has_speaker_profile_voice_state=cat.has_constraint("ck_speaker_profile_voice_state"),
        # v480: live sessions (issue #69). Keyed on the last constraint the revision creates;
        # the table's CHECKs come after ``media_file.live`` and every index.
        has_live_sessions=cat.has_constraint("ck_live_session_values"),
        # v481: the record of accepted model licences (D15). Keyed on the last constraint the
        # revision creates.
        has_model_licence_acceptance=cat.has_constraint("ck_model_licence_acceptance_by"),
        # v482: how a browser plays a file's original (on-demand playback). Keyed on the CHECK
        # the revision creates last.
        has_media_playback_profile=cat.has_constraint("ck_media_file_playback_profile_object"),
        # v483: the speaker-count inputs are gone. It leaves nothing to key on, so the arm needs
        # their ABSENCE (the v379 shape): any of the columns or saved rows it deletes still
        # present means it has not run. The row query reads the revision's own predicate and is
        # skipped, like v434's, on a database without the table.
        has_speaker_count_inputs=_has_speaker_count_inputs(cat, tables),
        # v484: the ASR task that ran, and the dead translated_text column gone (E-7). Keyed on
        # the CHECK, the last object the revision creates.
        has_media_file_asr_task=cat.has_constraint("ck_media_file_asr_task"),
        # v486: the CPU-Whisper cold-start column and the stored Hugging Face token are gone. It
        # leaves nothing to key on, so the arm needs their ABSENCE (the v379 shape). The settings
        # row is read only where system_settings exists, as v434's rows are.
        has_removed_feature_leftovers=_has_removed_feature_leftovers(cat, tables),
        # v490-v492: per-task LLM assignment, connection health, per-connection usage. Each keys
        # on the last constraint its revision creates; v492's index is built after the upgrade
        # and is never probed.
        has_llm_task_assignment=cat.has_constraint("ck_llm_task_assignment_task"),
        has_llm_connection_health=cat.has_constraint("ck_user_llm_settings_provider_options"),
        has_usage_event_llm_config=cat.has_constraint("fk_usage_event_llm_config"),
        # v493: note-template columns on summary_prompt (#562). Keyed on the CHECK the revision
        # creates last.
        has_summary_prompt_template_fields=cat.has_constraint("ck_summary_prompt_text_sha256"),
        # v494: ``media_file.source_kind``, keyed on its CHECK (created last). The partial index is
        # built after the upgrade and is never probed.
        has_media_file_source_kind=cat.has_constraint("ck_media_file_source_kind"),
        # v495: ``user_llm_settings.is_enabled`` (NOT NULL DEFAULT true). Nothing else comes with
        # it, so the column itself is the marker.
        has_llm_connection_is_enabled=cat.has_column("user_llm_settings", "is_enabled"),
        # v496: a data-only revision that always writes its record row, so the row is the marker.
        # Read only where system_settings exists, as v486's row is.
        has_unserved_model_replacement_record="system_settings" in tables
        and cat.has_setting("asr.unserved_model_replacement"),
        # v497: a data-only revision that always writes its target row, so the row is the marker.
        has_search_chunk_settings="system_settings" in tables
        and cat.has_setting("search.chunk_target_words"),
    )


def matches_v463(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v463."""
    return matches_v462(f) and f.data_safety.has_media_file_trash


def matches_v464(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v464."""
    return matches_v463(f) and f.data_safety.has_erasure_grace_subject_index


def matches_v465(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v465."""
    return matches_v464(f) and f.data_safety.has_user_hidden_media


def matches_v467(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v467."""
    return matches_v465(f) and f.data_safety.has_content_hold_authority


def matches_v468(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v468."""
    return matches_v467(f) and f.data_safety.has_organization_owner


def matches_v469(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v469."""
    return matches_v468(f) and f.data_safety.has_media_file_audio_streams


def matches_v470(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v470."""
    return matches_v469(f) and f.data_safety.has_requested_source_language


def matches_v471(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v471."""
    return matches_v470(f) and f.data_safety.has_owner_since


def matches_v472(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v472."""
    return matches_v471(f) and f.data_safety.has_audit_outbox_line_written


def matches_v473(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v473."""
    return matches_v472(f) and f.data_safety.has_service_token


def matches_v474(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v474."""
    return matches_v473(f) and f.data_safety.has_chat_message_source


def matches_v475(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v475."""
    return matches_v474(f) and f.data_safety.has_search_index_run


def matches_v476(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v476."""
    return matches_v475(f) and f.data_safety.has_search_embedding_spaces


def matches_v477(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v477."""
    return matches_v476(f) and f.data_safety.has_search_tenant_move_runs


def matches_v478(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v478."""
    return matches_v477(f) and f.data_safety.has_pipeline_stage_record


def matches_v479(f: SchemaFacts) -> bool:
    """Whether the facts match the schema of revision v479."""
    return (
        matches_v478(f)
        and f.data_safety.has_voiceprint_upgrade_tables
        and f.data_safety.has_speaker_profile_voice_state
    )


def matches_v480(f: SchemaFacts) -> bool:
    """Whether the live session tables (v480) exist on top of v479's schema."""
    return matches_v479(f) and f.data_safety.has_live_sessions


def matches_v481(f: SchemaFacts) -> bool:
    """v480 plus the model licence acceptance table."""
    return matches_v480(f) and f.data_safety.has_model_licence_acceptance


def matches_v482(f: SchemaFacts) -> bool:
    """The schema carries v482's playback profile on top of v481's."""
    return matches_v481(f) and f.data_safety.has_media_playback_profile


def matches_v483(f: SchemaFacts) -> bool:
    """v483 leaves no marker: every column and saved row it removes must be gone."""
    return matches_v482(f) and not f.data_safety.has_speaker_count_inputs


def matches_v484(f: SchemaFacts) -> bool:
    """A schema that has v483 and the ``asr_task`` CHECK."""
    return matches_v483(f) and f.data_safety.has_media_file_asr_task


def matches_v486(f: SchemaFacts) -> bool:
    """v486 leaves no marker: the column and the stored token it removes must be gone."""
    return matches_v484(f) and not f.data_safety.has_removed_feature_leftovers


def matches_v490(f: SchemaFacts) -> bool:
    """v486 plus the per-task LLM assignment table."""
    return matches_v486(f) and f.data_safety.has_llm_task_assignment


def matches_v491(f: SchemaFacts) -> bool:
    """v490 plus the connection health columns and provider options."""
    return matches_v490(f) and f.data_safety.has_llm_connection_health


def matches_v492(f: SchemaFacts) -> bool:
    """v491 plus the usage event's connection key."""
    return matches_v491(f) and f.data_safety.has_usage_event_llm_config


def matches_v493(f: SchemaFacts) -> bool:
    """v492 plus the note-template columns on ``summary_prompt``."""
    return matches_v492(f) and f.data_safety.has_summary_prompt_template_fields


def matches_v494(f: SchemaFacts) -> bool:
    """v493 plus the media file's origin column."""
    return matches_v493(f) and f.data_safety.has_media_file_source_kind


def matches_v495(f: SchemaFacts) -> bool:
    """v494 plus the connection's enabled flag."""
    return matches_v494(f) and f.data_safety.has_llm_connection_is_enabled


def matches_v496(f: SchemaFacts) -> bool:
    """v495 plus the record of the replaced local-model choices."""
    return matches_v495(f) and f.data_safety.has_unserved_model_replacement_record


def matches_v497(f: SchemaFacts) -> bool:
    """v496 plus the chunk-size settings rows."""
    return matches_v496(f) and f.data_safety.has_search_chunk_settings


ARMS: tuple[Arm, ...] = (
    (matches_v497, "v497_seed_search_chunk_settings"),
    (matches_v496, "v496_replace_unserved_local_models"),
    (matches_v495, "v495_add_llm_connection_is_enabled"),
    (matches_v494, "v494_add_media_file_source_kind"),
    (matches_v493, "v493_add_summary_prompt_template_fields"),
    (matches_v492, "v492_add_usage_event_llm_config"),
    (matches_v491, "v491_add_llm_connection_health"),
    (matches_v490, "v490_add_llm_task_assignment"),
    (matches_v486, "v486_drop_removed_feature_leftovers"),
    (matches_v484, "v484_add_media_file_asr_task"),
    (matches_v483, "v483_drop_speaker_count_inputs"),
    (matches_v482, "v482_add_media_playback_profile"),
    (matches_v481, "v481_add_model_licence_acceptance"),
    (matches_v480, "v480_add_live_sessions"),
    (matches_v479, "v479_add_voiceprint_upgrade"),
    (matches_v478, "v478_add_pipeline_stage_record"),
    (matches_v477, "v477_add_search_tenant_move_runs"),
    (matches_v476, "v476_add_search_embedding_spaces"),
    (matches_v475, "v475_add_search_index_run"),
    (matches_v474, "v474_add_chat_message_source"),
    (matches_v473, "v473_add_service_tokens"),
    (matches_v472, "v472_add_audit_outbox_line_written"),
    (matches_v471, "v471_add_owner_since"),
    (matches_v470, "v470_add_requested_source_language"),
    (matches_v469, "v469_add_media_file_audio_streams"),
    (matches_v468, "v468_add_organization_owner"),
    (matches_v467, "v467_add_content_hold_authority"),
    (matches_v465, "v465_add_user_hidden_media"),
    (matches_v464, "v464_generalise_erasure_grace_index"),
    (matches_v463, "v463_add_media_file_trash"),
)
