"""Issue #791: Docker's backend healthcheck probes readiness, not bare liveness."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_backend_healthcheck_probes_health_ready():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    test = compose["services"]["backend"]["healthcheck"]["test"]
    assert test[0] == "CMD-SHELL", test
    # Both branches probe /health/ready and fail on the 503 readiness returns: the stdlib probe on
    # any non-2xx (test_http_probe.py), curl -sf on >= 400. The timeouts make them exit fast
    # instead of being killed by Docker's healthcheck timeout. The shape itself:
    # test_backend_image_probes_use_no_curl.py.
    assert test[1].count("--connect-timeout 2 --max-time 4 http://localhost:8080/health/ready") == 2
