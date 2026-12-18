"""
Service for managing system-wide settings.

Provides a clean interface for getting and setting system configuration
with type conversion and caching support.
"""

import contextlib
import json
import logging
from typing import Any

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.constants.transcription import DEFAULT_GARBAGE_CLEANUP_ENABLED
from app.core.constants.transcription import DEFAULT_GARBAGE_CLEANUP_THRESHOLD
from app.core.constants.transcription import DEFAULT_TRANSCRIPTION_FAIR_SHARE_THRESHOLD
from app.core.constants.transcription import TRANSCRIPTION_FAIR_SHARE_THRESHOLD_KEY
from app.core.env import is_truthy
from app.core.env import parse_bool
from app.models.system_settings import SystemSettings

logger = logging.getLogger(__name__)


def _db_get_setting(db: Session, key: str, default: str | None = None) -> str | None:
    """Read a single setting directly from the database (no cache).

    Used by the in-process settings cache on a miss; kept separate so the cache
    can fetch without re-entering ``get_setting`` (which routes back through the
    cache).
    """
    setting = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    if setting is None:
        return default
    return str(setting.value) if setting.value is not None else None


def get_setting(db: Session, key: str, default: str | None = None) -> str | None:
    """
    Get a system setting by key.

    Reads are served from the in-process TTL cache
    (``app.core.settings.settings_cache``), which falls through to the database on a miss
    and bypasses entirely under tests / when ``SETTINGS_CACHE_TTL == 0``. The
    ``get_setting_int`` / ``get_setting_bool`` / ``get_system_media_sources`` wrappers
    funnel through here, so they are cached for free. Writes via ``set_setting``
    / ``_set_settings_batch`` (and ``search/settings_service``) bust the key.

    Args:
        db: Database session
        key: Setting key (e.g., 'transcription.max_retries')
        default: Default value if setting doesn't exist

    Returns:
        Setting value as string, or default if not found
    """
    from app.core.settings import settings_cache

    return settings_cache.cached_get(db, key, default)


def get_setting_int(db: Session, key: str, default: int = 0) -> int:
    """
    Get a system setting as an integer.

    Args:
        db: Database session
        key: Setting key
        default: Default value if setting doesn't exist or can't be converted

    Returns:
        Setting value as integer
    """
    value = get_setting(db, key)
    if value is None:
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        logger.warning(
            f"Could not convert setting '{key}' value '{value}' to int, using default {default}"
        )
        return default


def get_setting_bool(db: Session, key: str, default: bool = False) -> bool:
    """
    Get a system setting as a boolean.

    Args:
        db: Database session
        key: Setting key
        default: Default value if setting doesn't exist

    Returns:
        Setting value as boolean
    """
    value = get_setting(db, key)
    if value is None:
        return default
    return is_truthy(value)


def get_settings_map(db: Session, keys: list[str]) -> dict[str, str | None]:
    """Fetch multiple settings in a single query. Returns {key: value_str | None}.

    Only keys that exist in the table are present in the result; callers should
    use ``.get(key)`` with their own default. Prefer this over multiple
    ``get_setting`` calls whenever a code path reads two or more keys — it
    collapses N round-trips into one SELECT.
    """
    rows = db.query(SystemSettings).filter(SystemSettings.key.in_(keys)).all()
    return {str(row.key): (str(row.value) if row.value is not None else None) for row in rows}


# Backwards-compatible private alias (internal callers predate the public name).
_get_settings_map = get_settings_map


def _int_val(v: str | None, default: int) -> int:
    """Parse a settings string as int."""
    if v is None:
        return default
    try:
        return int(v)
    except (ValueError, TypeError):
        return default


def set_setting(
    db: Session, key: str, value: Any, description: str | None = None
) -> SystemSettings:
    """
    Set a system setting.

    Args:
        db: Database session
        key: Setting key
        value: Setting value (will be converted to string)
        description: Optional description for the setting

    Returns:
        Updated or created SystemSettings object
    """
    str_value = str(value).lower() if isinstance(value, bool) else str(value)

    # One upsert (PostgreSQL docs, INSERT, "ON CONFLICT Clause"): a concurrent first
    # write of the same key waits for the other and then updates, where a read-then-insert
    # failed the second writer on the unique index. Last writer wins, as for an update.
    insert_stmt = pg_insert(SystemSettings).values(
        key=key, value=str_value, description=description, updated_at=func.now()
    )
    changes: dict[str, Any] = {"value": insert_stmt.excluded.value, "updated_at": func.now()}
    if description is not None:
        changes["description"] = insert_stmt.excluded.description
    db.execute(insert_stmt.on_conflict_do_update(index_elements=[SystemSettings.key], set_=changes))
    db.commit()
    setting = db.execute(select(SystemSettings).where(SystemSettings.key == key)).scalar_one()

    # Bust the in-process cache so this writer (and every other reader in the
    # process) sees the new value immediately.
    from app.core.settings import settings_cache

    settings_cache.invalidate(key)
    return setting


def insert_setting_if_absent(
    db: Session, key: str, value: Any, description: str | None = None
) -> str | None:
    """Create a setting only when no row holds ``key``; return the stored value either way.

    ``INSERT ... ON CONFLICT (key) DO NOTHING`` (PostgreSQL docs, INSERT, "ON CONFLICT
    Clause"): a concurrent writer of the same key waits for the other transaction and then
    inserts nothing, where :func:`set_setting`'s read-then-insert fails the second writer on
    the unique index. The value returned is whichever writer's row won.
    """
    str_value = str(value).lower() if isinstance(value, bool) else str(value)
    db.execute(
        pg_insert(SystemSettings)
        .values(key=key, value=str_value, description=description)
        .on_conflict_do_nothing(index_elements=[SystemSettings.key])
    )
    db.commit()

    from app.core.settings import settings_cache

    settings_cache.invalidate(key)
    stored: str | None = db.execute(
        select(SystemSettings.value).where(SystemSettings.key == key)
    ).scalar_one_or_none()
    return stored


def _set_settings_batch(db: Session, updates: dict[str, tuple[Any, str | None]]) -> None:
    """
    Update multiple settings in a single round-trip.

    Fetches all affected keys in one SELECT, applies changes in memory,
    then commits once.

    Args:
        updates: Mapping of {key: (value, description)} to write.
    """
    keys = list(updates.keys())
    existing = {
        str(row.key): row
        for row in db.query(SystemSettings).filter(SystemSettings.key.in_(keys)).all()
    }
    for key, (value, description) in updates.items():
        str_value = str(value).lower() if isinstance(value, bool) else str(value)
        if key in existing:
            existing[key].value = str_value
            if description is not None:
                existing[key].description = description
        else:
            db.add(SystemSettings(key=key, value=str_value, description=description))
    db.commit()

    # Bust every written key in the in-process cache.
    from app.core.settings import settings_cache

    for key in updates:
        settings_cache.invalidate(key)


def get_retry_config(db: Session) -> dict:
    """
    Get retry configuration as a structured dict.

    Returns:
        Dictionary with retry configuration:
        - max_retries: int (0 = unlimited)
        - retry_limit_enabled: bool
        - fair_share_threshold: int, queued runs per user before later ones are queued
          behind other users' (0 = off; ``services/transcription_fairness.py``)
    """
    return {
        "max_retries": get_setting_int(db, "transcription.max_retries", 3),
        "retry_limit_enabled": get_setting_bool(db, "transcription.retry_limit_enabled", True),
        "fair_share_threshold": get_setting_int(
            db, TRANSCRIPTION_FAIR_SHARE_THRESHOLD_KEY, DEFAULT_TRANSCRIPTION_FAIR_SHARE_THRESHOLD
        ),
    }


def should_retry_file(db: Session, retry_count: int) -> bool:
    """
    Check if a file should be retried based on system settings.

    Args:
        db: Database session
        retry_count: Current retry count for the file

    Returns:
        True if the file should be retried, False otherwise
    """
    config = get_retry_config(db)

    # If retry limit is disabled, always allow retries
    if not config["retry_limit_enabled"]:
        return True

    # 0 means unlimited retries -- documented here, in admin.py's settings
    # response, and in schemas/admin.py's validator message ("0 = unlimited").
    # `retry_count < 0` is never true, so without this branch an admin setting
    # 0 meaning "never give up" got the opposite: zero retries, immediately.
    max_retries = config["max_retries"]
    if max_retries == 0:
        return True

    return bool(retry_count < max_retries)


def retry_ceiling_message(db: Session, retry_count: int) -> str | None:
    """Return the "max retries reached" detail for *retry_count*, or None if retries remain.

    Single source for the message AND the ceiling determination, shared by every retry entry
    point: ``api/endpoints/user_files.py``'s ``POST /my-files/{uuid}/retry`` (the one the SPA
    calls), ``api/endpoints/files/management.py``'s ``POST /files/{uuid}/retry``, the same
    module's ``POST /management/bulk-action`` for both its ``retry`` and ``reprocess`` actions
    (``_handle_retry_action`` / ``_handle_reprocess_action``), and
    ``api/endpoints/tasks.py``'s ``POST /tasks/retry/{uuid}``. An earlier fix added a ceiling
    check to only the first two of these; the admin-tunable retry limit stayed fully
    bypassable through bulk retry/reprocess and the tasks-router retry route until a later
    audit pass closed all three. This function does not raise — service code doesn't raise
    ``fastapi.HTTPException`` (that's an endpoint-layer concern, see
    ``backend/app/api/CLAUDE.md``) — callers turn a non-``None`` result into their own 400.

    Args:
        db: Database session.
        retry_count: The file's current ``retry_count`` (NULL-normalized by the caller).

    Returns:
        A user-facing detail string if the ceiling is reached, else None.
    """
    if should_retry_file(db, retry_count):
        return None
    config = get_retry_config(db)
    return f"File has reached maximum retry attempts ({config['max_retries']}). Contact admin for help."


def update_retry_config(
    db: Session,
    max_retries: int | None = None,
    retry_limit_enabled: bool | None = None,
    fair_share_threshold: int | None = None,
) -> dict:
    """
    Update retry configuration.

    Args:
        db: Database session
        max_retries: New max retries value (None to keep current)
        retry_limit_enabled: New enabled state (None to keep current)
        fair_share_threshold: New per-user fair-share threshold (None to keep current)

    Returns:
        Updated retry configuration
    """
    if max_retries is not None:
        set_setting(
            db,
            "transcription.max_retries",
            max_retries,
            "Maximum number of retry attempts for failed transcriptions (0 = unlimited)",
        )

    if retry_limit_enabled is not None:
        set_setting(
            db,
            "transcription.retry_limit_enabled",
            retry_limit_enabled,
            "Whether to enforce retry limits on transcription processing",
        )

    if fair_share_threshold is not None:
        set_setting(
            db,
            TRANSCRIPTION_FAIR_SHARE_THRESHOLD_KEY,
            fair_share_threshold,
            "Queued or running transcriptions per user before that user's later runs are "
            "queued behind other users' (0 = off)",
        )

    return get_retry_config(db)


def get_garbage_cleanup_config(db: Session) -> dict:
    """
    Get garbage cleanup configuration as a structured dict.

    Returns:
        Dictionary with garbage cleanup configuration:
        - garbage_cleanup_enabled: bool
        - max_word_length: int (default: 50)
    """
    return {
        "garbage_cleanup_enabled": get_setting_bool(
            db, "transcription.garbage_cleanup_enabled", DEFAULT_GARBAGE_CLEANUP_ENABLED
        ),
        "max_word_length": get_setting_int(
            db, "transcription.max_word_length", DEFAULT_GARBAGE_CLEANUP_THRESHOLD
        ),
    }


def get_effective_garbage_cleanup_config(db: Session, user_id: int) -> dict:
    """Effective garbage-cleanup config for one user: user pref > system default > constant.

    The system value (``transcription.garbage_cleanup_enabled`` / ``.max_word_length``,
    admin API ``/admin/settings/garbage-cleanup``) is the deployment default. A user who
    has never saved the setting has no row and so inherits it; a saved row overrides it.
    The user's "threshold" is the same quantity as the system's ``max_word_length``: the
    longest unbroken token that is kept.

    Returns:
        ``{"garbage_cleanup_enabled": bool, "max_word_length": int}``
    """
    from app import models

    config = get_garbage_cleanup_config(db)
    rows = (
        db.query(models.UserSetting)
        .filter(
            models.UserSetting.user_id == user_id,
            models.UserSetting.setting_key.in_(
                [
                    "transcription_garbage_cleanup_enabled",
                    "transcription_garbage_cleanup_threshold",
                ]
            ),
        )
        .all()
    )
    stored = {r.setting_key: r.setting_value for r in rows}

    enabled = stored.get("transcription_garbage_cleanup_enabled")
    if enabled is not None:
        config["garbage_cleanup_enabled"] = str(enabled).lower() == "true"
    threshold = stored.get("transcription_garbage_cleanup_threshold")
    if threshold is not None:
        # Same 20-200 bounds the admin API enforces; a smaller stored value would make
        # ordinary words count as "too long". An unparseable value keeps the deployment default.
        with contextlib.suppress(TypeError, ValueError):
            config["max_word_length"] = min(200, max(20, int(threshold)))
    return config


def update_garbage_cleanup_config(
    db: Session,
    garbage_cleanup_enabled: bool | None = None,
    max_word_length: int | None = None,
) -> dict:
    """
    Update garbage cleanup configuration.

    Args:
        db: Database session
        garbage_cleanup_enabled: New enabled state (None to keep current)
        max_word_length: New max word length threshold (None to keep current)

    Returns:
        Updated garbage cleanup configuration
    """
    if garbage_cleanup_enabled is not None:
        set_setting(
            db,
            "transcription.garbage_cleanup_enabled",
            garbage_cleanup_enabled,
            "Whether to clean up garbage words (very long words with no spaces) during transcription",
        )

    if max_word_length is not None:
        set_setting(
            db,
            "transcription.max_word_length",
            max_word_length,
            "Maximum word length threshold for garbage detection (words longer than this with no spaces are replaced)",
        )

    return get_garbage_cleanup_config(db)


def get_retention_config(db: Session) -> dict:
    """
    Get file retention configuration as a structured dict.

    Fetches all seven retention keys in a single database query.

    Returns:
        Dictionary with file retention configuration:
        - retention_enabled: bool (whether auto-deletion is active)
        - retention_days: int (files older than this are deleted)
        - delete_error_files: bool (whether to also delete error-status files)
        - run_time: str (HH:MM daily schedule time)
        - timezone: str (IANA timezone string)
        - last_run: str|None (ISO UTC timestamp of last run)
        - last_run_deleted: int (files deleted in last run)
        - trash_retention_days: int (days a deleted file stays in the trash, issue #1101)
    """
    from app.core.constants.trash import TRASH_RETENTION_DAYS_KEY

    row = _get_settings_map(
        db,
        [
            TRASH_RETENTION_DAYS_KEY,
            "files.retention_enabled",
            "files.retention_days",
            "files.delete_error_files",
            "files.retention_run_time",
            "files.retention_timezone",
            "files.retention_last_run",
            "files.retention_last_run_deleted",
        ],
    )
    return {
        "retention_enabled": parse_bool(row.get("files.retention_enabled"), False),
        "retention_days": _int_val(row.get("files.retention_days"), 90),
        "delete_error_files": parse_bool(row.get("files.delete_error_files"), False),
        "run_time": row.get("files.retention_run_time") or "02:00",
        "timezone": row.get("files.retention_timezone") or "UTC",
        "last_run": row.get("files.retention_last_run"),
        "last_run_deleted": _int_val(row.get("files.retention_last_run_deleted"), 0),
        "trash_retention_days": _clamp_trash_days(row.get(TRASH_RETENTION_DAYS_KEY)),
    }


def _clamp_trash_days(raw: str | None) -> int:
    from app.core.constants.trash import DEFAULT_TRASH_RETENTION_DAYS
    from app.core.constants.trash import MAX_TRASH_RETENTION_DAYS
    from app.core.constants.trash import MIN_TRASH_RETENTION_DAYS

    days = _int_val(raw, DEFAULT_TRASH_RETENTION_DAYS)
    return max(MIN_TRASH_RETENTION_DAYS, min(MAX_TRASH_RETENTION_DAYS, days))


def get_trash_retention_days(db: Session) -> int:
    """Days a deleted file stays in the trash (issue #1101), clamped to the allowed range."""
    from app.core.constants.trash import TRASH_RETENTION_DAYS_KEY

    return _clamp_trash_days(get_setting(db, TRASH_RETENTION_DAYS_KEY))


def update_retention_config(
    db: Session,
    retention_enabled: bool | None = None,
    retention_days: int | None = None,
    delete_error_files: bool | None = None,
    run_time: str | None = None,
    timezone: str | None = None,
    trash_retention_days: int | None = None,
) -> dict:
    """
    Update file retention configuration.

    All provided (non-None) fields are written in a single database round-trip.

    Args:
        db: Database session
        retention_enabled: New enabled state (None to keep current)
        retention_days: New retention window in days (None to keep current)
        delete_error_files: Whether to also delete error files (None to keep current)
        run_time: New HH:MM daily schedule time (None to keep current)
        timezone: New IANA timezone string (None to keep current)
        trash_retention_days: Days a deleted file stays in the trash (None to keep current).
            Applies to files trashed from now on; a file already in the trash keeps the
            ``purge_after`` it was given.

    Returns:
        Updated retention configuration
    """
    from app.core.constants.trash import TRASH_RETENTION_DAYS_KEY

    updates: dict[str, tuple[Any, str | None]] = {}

    if retention_enabled is not None:
        updates["files.retention_enabled"] = (
            retention_enabled,
            "Enable automatic deletion of old completed transcription files",
        )
    if retention_days is not None:
        updates["files.retention_days"] = (
            retention_days,
            "Delete completed files older than this many days (requires retention_enabled=true)",
        )
    if delete_error_files is not None:
        updates["files.delete_error_files"] = (
            delete_error_files,
            "Also delete files in error status during retention runs",
        )
    if run_time is not None:
        updates["files.retention_run_time"] = (
            run_time,
            "Daily scheduled run time in HH:MM format",
        )
    if timezone is not None:
        updates["files.retention_timezone"] = (
            timezone,
            "IANA timezone for the scheduled run (e.g. America/New_York)",
        )

    if trash_retention_days is not None:
        updates[TRASH_RETENTION_DAYS_KEY] = (
            trash_retention_days,
            "Days a deleted file stays in the trash before it is destroyed",
        )

    if updates:
        _set_settings_batch(db, updates)

    return get_retention_config(db)


# ---------------------------------------------------------------------------
# Protected Media Sources Configuration
# ---------------------------------------------------------------------------
# Stores media source hosts, credentials, and provider type in DB.
# Replaces the old MEDIACMS_ALLOWED_HOSTS env variable approach.
# ---------------------------------------------------------------------------


def get_system_media_sources(db: Session) -> list[dict]:
    """Get all configured protected media sources.

    Each source is stored as a JSON object with:
    - id: unique identifier (auto-generated)
    - hostname: the host that triggers this provider
    - provider_type: "mediacms" (extensible to future providers)
    - username: stored credential username (may be empty)
    - password: stored credential password (may be empty)
    - verify_ssl: whether to verify SSL certificates
    - label: optional display name
    """
    raw = get_setting(db, "media_sources.list")
    if not raw:
        return []
    try:
        sources = json.loads(raw)
        return sources if isinstance(sources, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def set_system_media_sources(db: Session, sources: list[dict]) -> list[dict]:
    """Replace the full list of protected media sources."""
    set_setting(
        db,
        "media_sources.list",
        json.dumps(sources),
        "Protected media sources configuration (hosts, credentials, providers)",
    )
    return sources
