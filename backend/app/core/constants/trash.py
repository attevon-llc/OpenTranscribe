"""Coded defaults and limits of the trash and its purge."""

# --- Trash (issue #1101) -------------------------------------------------------------------
# A person's delete moves a file to the trash; the hourly ``files.purge_trash`` beat task
# destroys it when ``purge_after`` passes. ``purge_after`` is stamped at trash time, so changing
# the window never shortens or extends a file already in the trash. Edited in Settings -> Data
# Management -> Retention (admin), no restart. Retention expiry does NOT go through the trash.
TRASH_RETENTION_DAYS_KEY = "files.trash_retention_days"
DEFAULT_TRASH_RETENTION_DAYS = 30
MIN_TRASH_RETENTION_DAYS = 1
MAX_TRASH_RETENTION_DAYS = 90
#: Most files one purge tick destroys; the rest wait for the next tick.
TRASH_PURGE_BATCH_SIZE = 200
