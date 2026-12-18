"""Queries behind the watch-source email configs and the links that subscribe sources to them."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.db.keyset import PAGE_LIMIT_DEFAULT
from app.db.keyset import Keyset
from app.db.keyset import after
from app.db.keyset import split_page
from app.models.email_notification_config import EmailNotificationConfig
from app.models.email_notification_config import WatchSourceEmail


def find_email_config(db: Session, config_uuid: str) -> EmailNotificationConfig | None:
    """The email config with this uuid, or ``None``."""
    return (
        db.query(EmailNotificationConfig)
        .filter(EmailNotificationConfig.uuid == config_uuid)
        .first()
    )


#: Name order, id as the tie-break; ``ix_email_notification_config_name_id`` (v504) serves it.
CONFIG_KEYSET = Keyset([EmailNotificationConfig.name, EmailNotificationConfig.id])


def _config_page(
    db: Session, stmt: Select[Any], limit: int, cursor: str | None
) -> tuple[list[EmailNotificationConfig], str | None]:
    stmt = after(stmt, CONFIG_KEYSET, CONFIG_KEYSET.parse(cursor))
    rows = db.execute(stmt.order_by(*CONFIG_KEYSET.order_by()).limit(limit + 1)).scalars().all()
    return split_page(rows, limit, CONFIG_KEYSET)


def list_email_configs_with_links(
    db: Session, *, limit: int = PAGE_LIMIT_DEFAULT, cursor: str | None = None
) -> tuple[list[EmailNotificationConfig], str | None]:
    """A keyset page of configs in name order, links loaded, and the cursor after it.

    ``selectinload`` because the response counts ``cfg.links``: lazily that is one extra
    query per config.

    Raises:
        InvalidCursorError: ``cursor`` is not a config-list cursor (the API answers 422).
    """
    stmt = select(EmailNotificationConfig).options(selectinload(EmailNotificationConfig.links))
    return _config_page(db, stmt, limit, cursor)


def list_configs_not_linked(
    db: Session, source_id: int, *, limit: int = PAGE_LIMIT_DEFAULT, cursor: str | None = None
) -> tuple[list[EmailNotificationConfig], str | None]:
    """A keyset page of the configs ``source_id`` does not notify yet, in name order.

    The exclusion is a NOT EXISTS on ``watch_source_email`` (its unique index on
    ``(watch_source_id, email_config_id)`` answers it), so a page is never short because
    linked configs were dropped after the read.

    Raises:
        InvalidCursorError: ``cursor`` is not a config-list cursor (the API answers 422).
    """
    linked = (
        select(WatchSourceEmail.id)
        .where(
            WatchSourceEmail.watch_source_id == source_id,
            WatchSourceEmail.email_config_id == EmailNotificationConfig.id,
        )
        .exists()
    )
    return _config_page(db, select(EmailNotificationConfig).where(~linked), limit, cursor)


def links_of_source(db: Session, source_id: int) -> list[WatchSourceEmail]:
    """The source's email links with each link's config loaded."""
    return (
        db.query(WatchSourceEmail)
        .options(selectinload(WatchSourceEmail.email_config))
        .filter(WatchSourceEmail.watch_source_id == source_id)
        .all()
    )


def find_link(db: Session, source_id: int, config_id: int) -> WatchSourceEmail | None:
    """The link between this source and config, or ``None``."""
    return (
        db.query(WatchSourceEmail)
        .filter(
            WatchSourceEmail.watch_source_id == source_id,
            WatchSourceEmail.email_config_id == config_id,
        )
        .first()
    )
