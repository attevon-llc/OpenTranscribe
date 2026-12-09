"""The columns the fast path writes, per table, in FK order (plan 7.4: "COPY in FK order").

A column left out takes its server default. Everything here is checked against the live models by
``test_scale_build_tables`` so a migration that renames a column fails there, not on a stack.
"""

from __future__ import annotations

#: Tables in the order they must be written (parents first) and deleted in reverse.
FK_ORDER: tuple[str, ...] = (
    "organization",
    "user",
    "organization_membership",
    "tag",
    "collection",
    "media_file",
    "speaker",
    "transcript_segment",
    "file_tag",
    "collection_member",
    "collection_share",
    "comment",
)

COPY_COLUMNS: dict[str, tuple[str, ...]] = {
    "organization": ("id", "uuid", "name", "slug", "is_active"),
    "organization_membership": ("id", "organization_id", "user_id", "role"),
    "user": (
        "id", "uuid", "email", "hashed_password", "full_name", "is_active", "is_superuser",
        "platform_super_admin_link_authorized", "role", "auth_type", "allow_local_fallback", "must_change_password", "email_verified",
        "created_at", "updated_at",
    ),
    "tag": (
        "id", "uuid", "name", "normalized_name", "user_id", "organization_id", "source",
        "created_at",
    ),
    "collection": (
        "id", "uuid", "name", "user_id", "organization_id", "created_at", "updated_at",
    ),
    "media_file": (
        "id", "uuid", "user_id", "organization_id", "filename", "storage_path", "upload_time",
        "duration", "duration_source", "file_size", "content_type", "language", "status",
        "summary_data", "summary_status", "media_format", "codec", "audio_channels",
        "audio_sample_rate", "title", "metadata_important",
    ),
    "speaker": (
        "id", "uuid", "user_id", "organization_id", "media_file_id", "name", "display_name",
        "created_at",
    ),
    "transcript_segment": (
        "id", "uuid", "media_file_id", "speaker_id", "start_time", "end_time", "text",
        "is_overlap", "confidence", "words",
    ),
    "file_tag": ("id", "uuid", "media_file_id", "tag_id", "source", "created_at"),
    "collection_member": ("id", "uuid", "collection_id", "media_file_id", "source", "added_at"),
    "collection_share": (
        "id", "uuid", "collection_id", "shared_by_id", "target_type", "target_user_id",
        "permission", "created_at",
    ),
    "comment": ("id", "uuid", "media_file_id", "user_id", "text", "timestamp", "created_at"),
}  # fmt: skip

#: ``media_file`` columns read from the seed file and copied to every clone (title is substituted).
SEED_FILE_COLUMNS: tuple[str, ...] = (
    "filename", "content_type", "file_size", "duration", "duration_source", "language",
    "summary_data", "summary_status", "media_format", "codec", "audio_channels",
    "audio_sample_rate", "title",
)  # fmt: skip
