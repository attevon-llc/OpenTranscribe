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
    service = yaml.safe_load(COMPOSE.read_text())["services"]["ot-engine"]
    return dict(item.split("=", 1) for item in service["environment"])


def test_the_engine_reaches_redis_with_the_stack_password() -> None:
    url = _engine_env().get("OT_ENGINE__LIVE__REDIS_URL", "")
    # The same shape the Celery broker URL uses: the password only when REDIS_PASSWORD is set.
    assert url == "redis://${REDIS_PASSWORD:+:${REDIS_PASSWORD}@}redis:6379/0"
