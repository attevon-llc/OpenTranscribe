"""``auth_config`` row reads for the auth-config and login-gate routers. None commit."""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Sequence

from sqlalchemy import ColumnElement
from sqlalchemy.orm import Session

from app.models.auth_config import AuthConfig
from app.models.auth_config import AuthConfigAudit


def configs_by_category(db: Session, categories: Collection[str]) -> dict[str, list[AuthConfig]]:
    """Every config row filed under each of ``categories``, one statement for all of them.

    Every requested category is a key, empty when it holds no row; rows keep ``id`` order.
    """
    grouped: dict[str, list[AuthConfig]] = {category: [] for category in categories}
    rows = (
        db.query(AuthConfig)
        .filter(AuthConfig.category.in_(list(grouped)))
        .order_by(AuthConfig.id)
        .all()
    )
    for row in rows:
        grouped[str(row.category)].append(row)
    return grouped


def get_config(db: Session, config_key: str) -> AuthConfig | None:
    """The row for ``config_key`` (the key is globally unique), or ``None``."""
    return db.query(AuthConfig).filter(AuthConfig.config_key == config_key).first()


def list_category(db: Session, category: str) -> list[AuthConfig]:
    """Every row filed under ``category``."""
    return db.query(AuthConfig).filter(AuthConfig.category == category).all()


def existing_config_keys(db: Session, config_keys: Collection[str]) -> set[str]:
    """Which of ``config_keys`` already have a row: one statement however many keys."""
    rows = db.query(AuthConfig.config_key).filter(AuthConfig.config_key.in_(config_keys)).all()
    return {str(row[0]) for row in rows}


def audit_rows(
    db: Session,
    *,
    config_key: str | None,
    config_keys: Collection[str] | None,
    after: ColumnElement[bool] | None,
    order_by: Sequence[ColumnElement[object]],
    limit: int,
) -> list[AuthConfigAudit]:
    """One page of audit rows.

    Filtered by ``config_key`` or, failing that, any of ``config_keys``; rows after the keyset
    predicate ``after``; at most ``limit`` in ``order_by`` order.
    """
    query = db.query(AuthConfigAudit)
    if config_key:
        query = query.filter(AuthConfigAudit.config_key == config_key)
    elif config_keys is not None:
        query = query.filter(AuthConfigAudit.config_key.in_(config_keys))
    if after is not None:
        query = query.filter(after)
    return query.order_by(*order_by).limit(limit).all()


def get_configs_by_keys(db: Session, config_keys: Collection[str]) -> dict[str, AuthConfig]:
    """``{config_key: row}`` for the keys that exist."""
    rows = db.query(AuthConfig).filter(AuthConfig.config_key.in_(config_keys)).all()
    return {row.config_key: row for row in rows}
