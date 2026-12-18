"""Which families the engine serves: the ``engine.engine_families`` kill switch and the deployment.

``engine.engine_families`` is a DB-backed ``SystemSettings`` with a coded default in
``core/constants.py`` (every family). A family runs only when it is listed AND this deployment
runs an engine at all (docker-compose.yml mounts its secret on every service that calls it). The
engine is the only local runtime, so a family that is not served is refused at dispatch.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.core.constants.engine_roles import DEFAULT_ENGINE_FAMILIES
from app.core.constants.engine_roles import ENGINE_FAMILIES_KEY
from app.core.constants.engine_roles import ENGINE_FAMILY_NAMES
from app.engine_client.client import engine_registered
from app.services.system.system_settings_service import get_settings_map

logger = logging.getLogger(__name__)


def parse_families(raw: str | None) -> frozenset[str]:
    """The listed families; an unknown name is dropped and logged, never trusted."""
    if raw is None:
        return frozenset(DEFAULT_ENGINE_FAMILIES)
    names = {part.strip().lower() for part in raw.split(",") if part.strip()}
    unknown = names - set(ENGINE_FAMILY_NAMES)
    if unknown:
        logger.warning("Ignoring unknown %s entries: %s", ENGINE_FAMILIES_KEY, sorted(unknown))
    return frozenset(names & set(ENGINE_FAMILY_NAMES))


def enabled_families(db: Session) -> frozenset[str]:
    """The families the engine serves in this deployment right now (empty when none)."""
    if not engine_registered():
        return frozenset()
    values = get_settings_map(db, [ENGINE_FAMILIES_KEY])
    return parse_families(values.get(ENGINE_FAMILIES_KEY))
