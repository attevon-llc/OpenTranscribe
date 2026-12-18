"""Coded defaults and limits of websocket notification types."""

# WebSocket notification types for search
NOTIFICATION_TYPE_REINDEX_PROGRESS = "reindex_progress"
NOTIFICATION_TYPE_REINDEX_COMPLETE = "reindex_complete"

# WebSocket notification types for embedding migration
NOTIFICATION_TYPE_MIGRATION_COMPLETE = "migration_complete"
NOTIFICATION_TYPE_MIGRATION_FINALIZED = "migration_finalized"

# Speaker clustering notification types
NOTIFICATION_TYPE_CLUSTERING_PROGRESS = "clustering_progress"
NOTIFICATION_TYPE_CLUSTERING_COMPLETE = "clustering_complete"
NOTIFICATION_TYPE_CLUSTERING_FILE_COMPLETE = "clustering_file_complete"

# Speaker attribute migration notification types
NOTIFICATION_TYPE_ATTRIBUTE_MIGRATION_PROGRESS = "attribute_migration_progress"
NOTIFICATION_TYPE_ATTRIBUTE_MIGRATION_COMPLETE = "attribute_migration_complete"

# Data integrity / orphan cleanup notification types
NOTIFICATION_TYPE_DATA_INTEGRITY_PROGRESS = "data_integrity_progress"
NOTIFICATION_TYPE_DATA_INTEGRITY_COMPLETE = "data_integrity_complete"

# Per-file post-processing task states (app/services/files/post_processing_status.py).
NOTIFICATION_TYPE_POST_PROCESSING_STATUS = "post_processing_status"

# Sharing notifications
NOTIFICATION_TYPE_COLLECTION_SHARED = "collection_shared"
NOTIFICATION_TYPE_COLLECTION_SHARE_REVOKED = "collection_share_revoked"
NOTIFICATION_TYPE_COLLECTION_SHARE_UPDATED = "collection_share_updated"
# Sent to the members who lose sight of a collection when it is restricted (#1275). The
# payload is the collection uuid only: they already knew it, and a name would disclose a
# restricted collection's existence to a person who no longer may know it.
NOTIFICATION_TYPE_COLLECTION_ACCESS_CHANGED = "collection_access_changed"
NOTIFICATION_TYPE_GROUP_MEMBER_ADDED = "group_member_added"
NOTIFICATION_TYPE_GROUP_MEMBER_REMOVED = "group_member_removed"

# Trash state changes (issue #1101), sent to the file's owner, the actor and the organization's
# admins. The payload is the file uuid and the trash dates; the file's own processing events
# are suppressed while it is in the trash (services/file_availability).
NOTIFICATION_TYPE_FILE_TRASHED = "file_trashed"
NOTIFICATION_TYPE_FILE_RESTORED = "file_restored"

# WebSocket notification types for auto-labeling
NOTIFICATION_TYPE_AUTO_LABEL_STATUS = "auto_label_status"

# WebSocket notification type for redaction completion.
NOTIFICATION_TYPE_REDACTION_STATUS = "redaction_status"
