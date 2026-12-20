"""Schema detection, v498 onward: privacy rights (#1132), v500's trigram extension, v501-v525.

v498 adds the voiceprint consent record and the speaker profile's consent state; v499 the data
subject request log and the privacy export job table; v500 the ``pg_trgm`` extension; v501 drops
two redundant ``media_file`` indexes; v502 lower-cases stored account emails (audit D9); v503 removes
seeded default rows that would hide a ``.env`` value (settings registry); v505 drops the unused
``ix_model_licence_acceptance_recent``; v523 adds the two partial indexes of the erasure ledger's
finished-row reads; v504 (chained after v523) adds the custom vocabulary uuid and three list paging
indexes (BE-10); v524 adds the withdrawn marker of a chat scope an erasure emptied (#1213); v525
widens the takedown link status with ``removed`` (#1213). This era
builds on the top rung of ``data_safety.py`` (``matches_v497``), which outgrew its size cap.
``probe()`` issues this era's queries after every older era's; ``ARMS`` is this era's slice of the
newest-first ladder (``ladder.py``), and its first arm is the top of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.db.schema_detect.data_safety import matches_v497

if TYPE_CHECKING:
    from app.db.schema_detect.catalog import Catalog
    from app.db.schema_detect.ladder import Arm
    from app.db.schema_detect.ladder import SchemaFacts


@dataclass(frozen=True)
class PrivacyRightsFacts:
    """Probe answers for v498 onward."""

    has_consent_record: bool
    has_dsr_and_export: bool
    has_pg_trgm: bool
    has_redundant_media_file_indexes: bool
    has_email_case_record: bool
    has_registry_seed_record: bool
    has_licence_recent_index: bool
    has_ledger_complete_indexes: bool
    has_list_paging_indexes: bool
    has_chat_scope_withdrawn: bool
    has_takedown_link_removed: bool


def probe(cat: Catalog, tables: list[str]) -> PrivacyRightsFacts:
    """Ask this era's questions of *cat*, in ladder order."""
    return PrivacyRightsFacts(
        # v498: the consent record and the profile's consent state. Keyed on the profile CHECK,
        # the last object the revision creates (after the table, its guard and the FK).
        has_consent_record=cat.has_constraint("ck_speaker_profile_consent_state"),
        # v499: the request log and the export jobs. Keyed on the request log's extension
        # CHECK, the last object the revision creates.
        has_dsr_and_export=cat.has_constraint("ck_dsr_extension"),
        # v500: the ``pg_trgm`` extension, the revision's only object. ``show_trgm`` is a function
        # the extension defines (``app.db.trigram_indexes.EXTENSION``); the GIN indexes are built
        # after the upgrade and never probed.
        has_pg_trgm=cat.has_function("show_trgm"),
        # v501: drops two redundant ``media_file`` indexes and leaves nothing to key on, so the
        # arm keys on their ABSENCE (the v486 shape): either one still there means not yet.
        has_redundant_media_file_indexes=cat.has_index("idx_media_file_uuid", table="media_file")
        or cat.has_index("ix_media_file_is_quarantined", table="media_file"),
        # v502: a data-only revision that always writes its record row, so the row is the marker
        # (the v496 shape). Read only where system_settings exists.
        has_email_case_record="system_settings" in tables
        and cat.has_setting("auth.email_case_normalisation"),
        # v503: data-only as well, and it always writes its record row (the v496 shape).
        has_registry_seed_record="system_settings" in tables
        and cat.has_setting("settings.registry_seed_check"),
        # v505: drops an unused index and leaves nothing to key on, so the arm keys on its
        # ABSENCE (the v501 shape).
        has_licence_recent_index=cat.has_index(
            "ix_model_licence_acceptance_recent", table="model_licence_acceptance"
        ),
        # v523: two partial indexes on the erasure ledger; both must exist.
        has_ledger_complete_indexes=cat.has_index(
            "ix_erasure_ledger_completed", table="erasure_ledger"
        )
        and cat.has_index("ix_erasure_ledger_index_check", table="erasure_ledger"),
        # v504 (chained after v523): keyed on the email config paging index, the last object
        # the revision creates (after the vocabulary uuid and the speaker profile index).
        has_list_paging_indexes=cat.has_index(
            "ix_email_notification_config_name_id", table="email_notification_config"
        ),
        # v524: the withdrawn marker on both chat tables; the project's is created last.
        has_chat_scope_withdrawn=cat.has_column("chat_project", "scope_withdrawn_at"),
        # v525: the status check is rewritten in place, so the marker is its definition naming
        # ``removed`` (the shape of v383's ``ck_user_auth_type_valid`` arm) and the ``removed_at`` column.
        has_takedown_link_removed=cat.has_constraint(
            "ck_takedown_notice_file_status_valid", definition_contains="removed"
        )
        and cat.has_column("takedown_notice_file", "removed_at"),
    )


def matches_v498(f: SchemaFacts) -> bool:
    """v497 plus the consent record and the profile's consent state."""
    return matches_v497(f) and f.privacy.has_consent_record


def matches_v499(f: SchemaFacts) -> bool:
    """v498 plus the data subject request log and the export jobs."""
    return matches_v498(f) and f.privacy.has_dsr_and_export


def matches_v500(f: SchemaFacts) -> bool:
    """v499 plus the ``pg_trgm`` extension."""
    return matches_v499(f) and f.privacy.has_pg_trgm


def matches_v501(f: SchemaFacts) -> bool:
    """v501 leaves no marker: both indexes it drops must be gone."""
    return matches_v500(f) and not f.privacy.has_redundant_media_file_indexes


def matches_v502(f: SchemaFacts) -> bool:
    """v501 plus the record of the account emails v502 lower-cased."""
    return matches_v501(f) and f.privacy.has_email_case_record


def matches_v503(f: SchemaFacts) -> bool:
    """v502 plus the record of the seeded registry rows v503 checked."""
    return matches_v502(f) and f.privacy.has_registry_seed_record


def matches_v505(f: SchemaFacts) -> bool:
    """v505 leaves no marker: v503 with the unused licence index gone."""
    return matches_v503(f) and not f.privacy.has_licence_recent_index


def matches_v523(f: SchemaFacts) -> bool:
    """v505 plus the two partial indexes of the erasure ledger's finished-row reads."""
    return matches_v505(f) and f.privacy.has_ledger_complete_indexes


def matches_v504(f: SchemaFacts) -> bool:
    """v523 plus the email config paging index, the last object v504 creates."""
    return matches_v523(f) and f.privacy.has_list_paging_indexes


def matches_v524(f: SchemaFacts) -> bool:
    """v504 plus the withdrawn marker on the chat scopes, the last column v524 creates."""
    return matches_v504(f) and f.privacy.has_chat_scope_withdrawn


def matches_v525(f: SchemaFacts) -> bool:
    """v524 plus the takedown link status check that lists ``removed``."""
    return matches_v524(f) and f.privacy.has_takedown_link_removed


ARMS: tuple[Arm, ...] = (
    (matches_v525, "v525_takedown_link_removed"),
    (matches_v524, "v524_chat_scope_withdrawn"),
    (matches_v504, "v504_public_ids_and_list_paging"),
    (matches_v523, "v523_erasure_ledger_complete_indexes"),
    (matches_v505, "v505_drop_model_licence_acceptance_recent_index"),
    (matches_v503, "v503_settings_registry"),
    (matches_v502, "v502_lowercase_user_emails"),
    (matches_v501, "v501_drop_redundant_media_file_indexes"),
    (matches_v500, "v500_add_pg_trgm_extension"),
    (matches_v499, "v499_add_data_subject_request_and_export"),
    (matches_v498, "v498_add_voiceprint_consent_record"),
)
