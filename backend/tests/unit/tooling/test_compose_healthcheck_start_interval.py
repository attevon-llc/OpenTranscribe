"""Every slow-interval healthcheck in the base compose file probes fast while the service starts.

``docker compose up --wait`` returns when each service is healthy. A service whose healthcheck
has ``interval: 30s`` and no ``start_interval`` is first probed 30 s after it starts, so a
service that was ready in 3 s still held the stack start for the rest of the interval. Compose
reference, Services, ``healthcheck``: ``start_interval`` is the probe interval used during
``start_period`` (Docker Engine 25.0 or later), and the repository already relies on it for the
backend and the workers.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

COMPOSE = Path(__file__).resolve().parents[4] / "docker-compose.yml"
SLOW_SECONDS = 15
_UNITS = {"s": 1, "m": 60, "h": 3600}


def _seconds(value: str) -> int:
    match = re.fullmatch(r"(\d+)([smh])", value)
    assert match, f"unparseable duration {value!r}"
    return int(match[1]) * _UNITS[match[2]]


def _healthchecks() -> dict[str, dict[str, str]]:
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    return {n: s["healthcheck"] for n, s in services.items() if "healthcheck" in s}


def _slow_with_start_period() -> list[str]:
    return sorted(
        n
        for n, h in _healthchecks().items()
        if "start_period" in h and "interval" in h and _seconds(h["interval"]) >= SLOW_SECONDS
    )


def test_the_file_still_has_slow_healthchecks_to_check() -> None:
    """Control: the parametrized test below would pass vacuously if the selection matched nothing."""
    assert len(_slow_with_start_period()) >= 8, _slow_with_start_period()


@pytest.mark.parametrize("name", _slow_with_start_period())
def test_a_slow_healthcheck_with_a_start_period_has_a_start_interval(name: str) -> None:
    check = _healthchecks()[name]
    assert "start_interval" in check, f"{name}: interval {check['interval']} without start_interval"
    assert _seconds(check["start_interval"]) < _seconds(check["interval"])
