"""
Prompt management utilities for AI summarization
"""

import logging
import uuid

from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.db.base import SessionLocal
from app.models import SummaryPrompt
from app.models import UserSetting
from app.services.access.tenant_sharing import shared_usable_by

# Database-only prompt management - no fallbacks needed

logger = logging.getLogger(__name__)


def get_user_active_prompt(
    user_id: int | None = None,
    db: Session | None = None,
    prompt_uuid: str | None = None,
) -> str:
    """
    Get the active summary prompt for a user, falling back to system default

    Args:
        user_id: User ID to get prompt for (None for system default)
        db: Optional database session (creates new one if not provided)

    Returns:
        The prompt text to use for summarization
    """
    return get_user_active_prompt_info(user_id, db, prompt_uuid=prompt_uuid)[0]


def get_user_active_prompt_info(
    user_id: int | None = None,
    db: Session | None = None,
    prompt_uuid: str | None = None,
) -> tuple[str, bool]:
    """
    Get the active summary prompt and whether it is a system default.

    Args:
        user_id: User ID to get prompt for (None for system default)
        db: Optional database session (creates new one if not provided)

    Returns:
        Tuple of (prompt_text, is_system_default)
    """
    should_close_db = db is None
    if db is None:
        db = SessionLocal()

    try:
        record = _resolve_active_prompt_record(user_id, db, prompt_uuid)
        if record is None:
            raise ValueError("No active system default prompt found in database")
        return str(record.prompt_text), bool(record.is_system_default)

    except Exception as e:
        logger.error(f"Error getting user active prompt for user {user_id}: {e}")
        raise

    finally:
        if should_close_db:
            db.close()


def _usable_by(user_id: int) -> ColumnElement[bool]:
    """Prompts ``user_id`` may run: a system default, their own, or one shared in their tenant.

    The one predicate behind both the explicit ``prompt_uuid`` branch and the stored
    active-prompt pointer. A pointer or a dispatched uuid outlives sharing and membership
    changes, so it is re-checked at use, never trusted.
    """
    return or_(
        SummaryPrompt.is_system_default,
        shared_usable_by(
            SummaryPrompt.user_id,
            SummaryPrompt.is_shared,
            user_id,
            org_col=SummaryPrompt.organization_id,
        ),
    )


def usable_prompt_by_uuid(
    db: Session, prompt_uuid: str, user_id: int | None
) -> SummaryPrompt | None:
    """The active prompt ``prompt_uuid`` when ``user_id`` may run it, else None.

    With no user (a job that has no owner) only a system default qualifies.
    """
    access = SummaryPrompt.is_system_default if user_id is None else _usable_by(user_id)
    found: SummaryPrompt | None = (
        db.query(SummaryPrompt)
        .filter(SummaryPrompt.uuid == prompt_uuid, SummaryPrompt.is_active, access)
        .first()
    )
    return found


def _resolve_active_prompt_record(
    user_id: int | None,
    db: Session,
    prompt_uuid: str | None = None,
) -> SummaryPrompt | None:
    """Resolve the SummaryPrompt row that would be used for summarization.

    Mirrors the resolution order used by ``get_user_active_prompt_info`` but
    returns the row (so callers can read text, flags, or bump usage_count)
    instead of just the text. Returns None only if no system default exists.

    Args:
        user_id: User ID (None for system default)
        db: Database session
        prompt_uuid: Optional explicit prompt UUID (collection default / manual)

    Returns:
        The resolved SummaryPrompt row, or None if no system default is available.
    """
    # An explicit prompt UUID (collection default, manual pick, retry) is used when it is active
    # AND the user may run it. The endpoint checks the caller; this is the gate for the paths
    # that have no caller (workers, retries, recovery).
    if prompt_uuid:
        prompt_by_uuid = usable_prompt_by_uuid(db, prompt_uuid, user_id)
        if prompt_by_uuid:
            logger.info(f"Using prompt by UUID: {prompt_by_uuid.name} ({prompt_uuid})")
            return prompt_by_uuid
        logger.warning(f"Prompt UUID {prompt_uuid} not found, inactive or not usable; falling back")

    # If no user specified, use the system default.
    if user_id is None:
        return get_system_default_prompt_record(db)

    # Resolve the user's active prompt setting.
    active_setting = (
        db.query(UserSetting)
        .filter(
            and_(
                UserSetting.user_id == user_id,
                UserSetting.setting_key == "active_summary_prompt_id",
            )
        )
        .first()
    )

    active_prompt: SummaryPrompt | None = None
    if active_setting and active_setting.setting_value:
        try:
            prompt_id = int(active_setting.setting_value)
            # Own, system, or shared within a tenant the owner and user share. The stored
            # pointer outlives sharing and membership changes, so it is re-checked here.
            active_prompt = (
                db.query(SummaryPrompt)
                .filter(
                    SummaryPrompt.id == prompt_id,
                    SummaryPrompt.is_active,
                    _usable_by(user_id),
                )
                .first()
            )
            if active_prompt is None:
                logger.warning(
                    f"User {user_id} active prompt {prompt_id} is missing, inactive or "
                    "not accessible; using the system default"
                )
        except (ValueError, TypeError):
            logger.warning(f"Invalid prompt ID in user setting: {active_setting.setting_value}")

    if not active_prompt:
        return get_system_default_prompt_record(db)

    return active_prompt


def resolve_active_prompt_record(
    user_id: int | None = None,
    db: Session | None = None,
    prompt_uuid: str | None = None,
) -> SummaryPrompt | None:
    """Public wrapper around :func:`_resolve_active_prompt_record` with db lifecycle."""
    should_close_db = db is None
    if db is None:
        db = SessionLocal()
    try:
        return _resolve_active_prompt_record(user_id, db, prompt_uuid)
    finally:
        if should_close_db:
            db.close()


def increment_prompt_usage(db: Session, prompt_id_or_uuid: int | str | uuid.UUID) -> None:
    """Increment ``usage_count`` by one for the given prompt (best-effort).

    Called once per successful summarization for the prompt actually used, so
    the shared library's ``usage_count DESC`` ordering and the "most used
    prompts" metric reflect real usage. Never raises — a counter bump must not
    fail the summarization task.

    Args:
        db: Database session
        prompt_id_or_uuid: Internal integer id or UUID/str of the prompt
    """
    try:
        query = db.query(SummaryPrompt)
        if isinstance(prompt_id_or_uuid, int):
            query = query.filter(SummaryPrompt.id == prompt_id_or_uuid)
        else:
            query = query.filter(SummaryPrompt.uuid == str(prompt_id_or_uuid))
        prompt = query.first()
        if prompt is None:
            return
        prompt.usage_count = (prompt.usage_count or 0) + 1
        db.commit()
    except SQLAlchemyError as e:
        logger.warning(
            f"Failed to increment usage_count for prompt {prompt_id_or_uuid}: {e}", exc_info=True
        )
        db.rollback()


def get_system_default_prompt_record(db: Session) -> SummaryPrompt | None:
    """
    Get the system default prompt row from database with intelligent fallback.

    Args:
        db: Database session

    Returns:
        The best-matching system default SummaryPrompt row, or None if no
        active system default prompt exists at all.
    """
    try:
        # First try to find a universal/general prompt
        logger.info("Querying for universal/general system prompt")
        default_prompt: SummaryPrompt | None = (
            db.query(SummaryPrompt)
            .filter(
                and_(
                    SummaryPrompt.is_system_default,
                    SummaryPrompt.content_type == "general",
                    SummaryPrompt.is_active,
                    or_(
                        SummaryPrompt.name.ilike("%universal%"),
                        SummaryPrompt.name.ilike("%general%"),
                    ),
                )
            )
            .first()
        )

        if default_prompt:
            logger.info(f"Found universal system prompt: {default_prompt.name}")
            return default_prompt

        # If no universal prompt found, fallback to any general system prompt
        logger.info("No universal prompt found, trying any general system prompt")
        default_prompt = (
            db.query(SummaryPrompt)
            .filter(
                and_(
                    SummaryPrompt.is_system_default,
                    SummaryPrompt.content_type == "general",
                    SummaryPrompt.is_active,
                )
            )
            .first()
        )

        if default_prompt:
            logger.info(f"Found general system prompt: {default_prompt.name}")
            return default_prompt

        # No "any active system prompt" last resort: the other system rows are internal
        # (speaker_identification returns a different JSON shape and is not a summary template).
        logger.error("No active general system prompt found in the database")
        return None

    except Exception as e:
        logger.error(f"Error getting system default prompt: {e}")
        raise
