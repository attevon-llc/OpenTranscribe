"""``email_notification_config`` lookup for the auth-mail designation. Does not commit."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from app.models.email_notification_config import EmailNotificationConfig


def find_email_config(db: Session, config_uuid: UUID | str) -> EmailNotificationConfig | None:
    """The email config with this public UUID, or ``None``."""
    return (
        db.query(EmailNotificationConfig)
        .filter(EmailNotificationConfig.uuid == config_uuid)
        .first()
    )
