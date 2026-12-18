"""The ``internal-rpc`` service is internal-only and the engine can find it (issue #69)."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
import yaml

from tests.fixtures.compose_tree import compose_files

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]


def _compose(name: str) -> dict[str, Any]:
    services: dict[str, Any] = yaml.safe_load((REPO / name).read_text(encoding="utf-8"))["services"]
    return services


def test_the_service_publishes_no_port_in_any_overlay():
    declared = {
        path.name: service
        for path in compose_files(REPO)
        if (
            service := (yaml.safe_load(path.read_text(encoding="utf-8")).get("services") or {}).get(
                "internal-rpc"
            )
        )
        is not None
    }
    assert "docker-compose.yml" in declared
    published = {name for name, svc in declared.items() if svc.get("ports") or svc.get("expose")}
    assert published == set()


def test_it_holds_the_secret_and_the_token_key_and_waits_for_the_schema():
    service = _compose("docker-compose.yml")["internal-rpc"]
    assert {"ot_engine_internal_secret", "ot_live_token_key"} <= set(service["secrets"])
    assert service["command"] == "python -m app.internal_rpc"
    assert service["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert "healthcheck" in service


def test_the_engines_default_control_url_names_this_service_and_port():
    defaults = tomllib.loads((REPO / "engine/config/defaults.toml").read_text(encoding="utf-8"))
    url = urlparse(defaults["live"]["control_url"])
    assert (url.hostname, url.port) == ("internal-rpc", 8720)
    assert "internal-rpc" in _compose("docker-compose.yml")


@pytest.mark.parametrize(
    "overlay",
    [
        "deploy/compose/dev/docker-compose.dev.yml",
        "deploy/compose/docker-compose.prod.yml",
        "deploy/compose/docker-compose.lite.yml",
        "deploy/compose/docker-compose.offline.yml",
        "deploy/compose/dev/docker-compose.bench.yml",
    ],
)
def test_every_image_overlay_gives_it_the_backend_image(overlay):
    assert "opentranscribe-backend" in _compose(overlay)["internal-rpc"]["image"]
