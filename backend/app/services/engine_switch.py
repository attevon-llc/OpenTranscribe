"""Whether the engine serves a family: the two ``engine.*`` settings and the deployment.

``engine.pipeline_backend`` (``python`` | ``engine``) and ``engine.engine_families`` are
DB-backed ``SystemSettings`` with coded defaults in ``core/constants.py``. A family runs on the
engine only when the backend is ``engine``, the family is listed AND this deployment runs an
engine at all (docker-compose.yml mounts its secret on every service that calls it): a
setting left on ``engine`` where no engine runs must not black-hole every job.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.core.constants import DEFAULT_ENGINE_FAMILIES
from app.core.constants import DEFAULT_ENGINE_PIPELINE_BACKEND
from app.core.constants import ENGINE_FAMILIES_KEY
from app.core.constants import ENGINE_FAMILY_NAMES
from app.core.constants import ENGINE_PIPELINE_BACKEND_ENGINE
from app.core.constants import ENGINE_PIPELINE_BACKEND_KEY
from app.engine_client.client import engine_registered
from app.services.system_settings_service import get_settings_map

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
    values = get_settings_map(db, [ENGINE_PIPELINE_BACKEND_KEY, ENGINE_FAMILIES_KEY])
    backend = (values.get(ENGINE_PIPELINE_BACKEND_KEY) or DEFAULT_ENGINE_PIPELINE_BACKEND).strip()
    if backend.lower() != ENGINE_PIPELINE_BACKEND_ENGINE or not engine_registered():
        return frozenset()
    return parse_families(values.get(ENGINE_FAMILIES_KEY))
