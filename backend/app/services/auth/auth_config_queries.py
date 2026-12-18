"""``auth_config`` row reads for the auth-config and login-gate routers. None commit."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy.orm import Session

from app.models.auth_config import AuthConfig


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


def get_configs_by_keys(db: Session, config_keys: Collection[str]) -> dict[str, AuthConfig]:
    """``{config_key: row}`` for the keys that exist."""
    rows = db.query(AuthConfig).filter(AuthConfig.config_key.in_(config_keys)).all()
    return {row.config_key: row for row in rows}
