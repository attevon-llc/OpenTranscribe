"""What the deployment must hand the engine for live sessions to work (issue #69, plan 3.3).

The engine cannot discover how to reach Redis when the stack's Redis has a password: token ids are
burnt there, and a session is refused when Redis cannot be reached.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

COMPOSE = Path(__file__).resolve().parents[3] / "docker-compose.yml"


def _engine_env() -> dict[str, str]:
    """The engine's ``KEY=value`` entries. A bare ``KEY`` (passed through only when the host sets
    it, e.g. ``OT_ENGINE__GPU__CLASSES``) has no value in the file and is left out."""
    service = yaml.safe_load(COMPOSE.read_text())["services"]["ot-engine"]
    pairs = (item.split("=", 1) for item in service["environment"] if "=" in item)
    return {key: value for key, value in pairs}


def test_the_engine_reaches_redis_with_the_stack_password() -> None:
    url = _engine_env().get("OT_ENGINE__LIVE__REDIS_URL", "")
    # The same shape the Celery broker URL uses: the password only when REDIS_PASSWORD is set.
    assert url == "redis://${REDIS_PASSWORD:+:${REDIS_PASSWORD}@}redis:6379/0"


def test_the_engine_allows_the_cross_origin_pages_the_api_allows() -> None:
    """One list of cross-origin pages, not two that drift: the engine's live socket takes the API's
    `CORS_ORIGINS` (the list `/api/ws` reuses for the same check), and nothing when it is unset.
    The page's own origin needs no entry on either side; a hard-coded dev port would serve only one
    development setup."""
    assert _engine_env().get("OT_ENGINE__LIVE__ALLOWED_ORIGINS") == "${CORS_ORIGINS:-}"
