"""Names for the websocket notification types; the values live in ``NotificationType``."""

from app.core.enums import NotificationType

# WebSocket notification types for search
NOTIFICATION_TYPE_REINDEX_PROGRESS = NotificationType.REINDEX_PROGRESS
NOTIFICATION_TYPE_REINDEX_COMPLETE = NotificationType.REINDEX_COMPLETE

# WebSocket notification types for embedding migration
NOTIFICATION_TYPE_MIGRATION_COMPLETE = NotificationType.MIGRATION_COMPLETE
NOTIFICATION_TYPE_MIGRATION_FINALIZED = NotificationType.MIGRATION_FINALIZED

# Speaker clustering notification types
NOTIFICATION_TYPE_CLUSTERING_PROGRESS = NotificationType.CLUSTERING_PROGRESS
NOTIFICATION_TYPE_CLUSTERING_COMPLETE = NotificationType.CLUSTERING_COMPLETE
NOTIFICATION_TYPE_CLUSTERING_FILE_COMPLETE = NotificationType.CLUSTERING_FILE_COMPLETE

# Speaker attribute migration notification types
NOTIFICATION_TYPE_ATTRIBUTE_MIGRATION_PROGRESS = NotificationType.ATTRIBUTE_MIGRATION_PROGRESS
NOTIFICATION_TYPE_ATTRIBUTE_MIGRATION_COMPLETE = NotificationType.ATTRIBUTE_MIGRATION_COMPLETE

# Data integrity / orphan cleanup notification types
NOTIFICATION_TYPE_DATA_INTEGRITY_PROGRESS = NotificationType.DATA_INTEGRITY_PROGRESS
NOTIFICATION_TYPE_DATA_INTEGRITY_COMPLETE = NotificationType.DATA_INTEGRITY_COMPLETE

# Per-file post-processing task states (app/services/files/post_processing_status.py).
NOTIFICATION_TYPE_POST_PROCESSING_STATUS = NotificationType.POST_PROCESSING_STATUS

# Sharing notifications
NOTIFICATION_TYPE_COLLECTION_SHARED = NotificationType.COLLECTION_SHARED
NOTIFICATION_TYPE_COLLECTION_SHARE_REVOKED = NotificationType.COLLECTION_SHARE_REVOKED
NOTIFICATION_TYPE_COLLECTION_SHARE_UPDATED = NotificationType.COLLECTION_SHARE_UPDATED
# Sent to the members who lose sight of a collection when it is restricted (#1275). The
# payload is the collection uuid only: they already knew it, and a name would disclose a
# restricted collection's existence to a person who no longer may know it.
NOTIFICATION_TYPE_COLLECTION_ACCESS_CHANGED = NotificationType.COLLECTION_ACCESS_CHANGED
NOTIFICATION_TYPE_GROUP_MEMBER_ADDED = NotificationType.GROUP_MEMBER_ADDED
NOTIFICATION_TYPE_GROUP_MEMBER_REMOVED = NotificationType.GROUP_MEMBER_REMOVED

# Trash state changes (issue #1101), sent to the file's owner, the actor and the organization's
# admins. The payload is the file uuid and the trash dates; the file's own processing events
# are suppressed while it is in the trash (services/file_availability).
NOTIFICATION_TYPE_FILE_TRASHED = NotificationType.FILE_TRASHED
NOTIFICATION_TYPE_FILE_RESTORED = NotificationType.FILE_RESTORED

# WebSocket notification types for auto-labeling
NOTIFICATION_TYPE_AUTO_LABEL_STATUS = NotificationType.AUTO_LABEL_STATUS

# WebSocket notification type for redaction completion.
NOTIFICATION_TYPE_REDACTION_STATUS = NotificationType.REDACTION_STATUS
