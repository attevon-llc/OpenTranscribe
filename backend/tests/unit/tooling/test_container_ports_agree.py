"""Container-side ports have one value in every file that repeats them (XL-4, row 8).

Sources: the engine's ``engine/config/defaults.toml`` (HTTP 8710, gRPC 8711, and the
``control_url`` it calls on the backend, 8720), ``backend/app/internal_rpc/server.py`` ``PORT``
(8720) and the ``EXPOSE`` of the backend image (8080). The copies: ``EXPOSE`` lines, every
``OT_ENGINE_URL`` and ``ADVERTISE_URL`` of the compose files, ``engine_client/location.py`` and
``admin_status.py`` defaults, the internal-rpc healthcheck, the three nginx configs, the dev
PKI nginx config, ``frontend/vite.config.ts`` and the backend scrape target of Prometheus.
Each check also runs on a fixture copy with one planted difference.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from tests.unit.tooling._drift import drift

ROOT = Path(__file__).resolve().parents[4]

#: finding id -> lane that fixes it. Empty: every copy agrees today.
KNOWN_DRIFT: dict[str, str] = {}

NGINX = (
    "frontend/nginx.conf",
    "frontend/nginx-pki.conf",
    "nginx/site.conf.template",
    "scripts/ops/pki/nginx-pki-dev.conf",
)
FILES = [
    "engine/config/defaults.toml",
    "engine/Dockerfile.prod",
    "backend/Dockerfile.prod",
    "backend/Dockerfile.lite",
    "backend/app/internal_rpc/server.py",
    "backend/app/engine_client/location.py",
    "backend/app/engine_client/admin_status.py",
    "frontend/vite.config.ts",
    "frontend/Dockerfile.prod",
    "deploy/monitoring/prometheus/prometheus.yml",
    *NGINX,
]


def _port(text: str, pattern: str) -> set[int]:
    return {int(p) for p in re.findall(pattern, text)}


def _expose(root: Path, rel: str) -> set[int]:
    ports: set[int] = set()
    for line in drift.read(root, rel).splitlines():
        if line.startswith("EXPOSE "):
            ports |= {int(p) for p in line.split()[1:]}
    return ports


def findings(root: Path) -> dict[str, str]:
    """Every container port written differently from its source."""
    out: dict[str, str] = {}

    def expect(key: str, found: set[int], want: set[int], what: str) -> None:
        if found != want:
            out[key] = f"{what}: {sorted(found)}, source says {sorted(want)}"

    defaults = tomllib.loads(drift.read(root, "engine/config/defaults.toml"))
    http = int(defaults["server"]["http_bind"].rsplit(":", 1)[1])
    grpc = int(defaults["server"]["grpc_bind"].rsplit(":", 1)[1])
    rpc_text = drift.read(root, "backend/app/internal_rpc/server.py")
    rpc = _port(rpc_text, r"(?m)^PORT = (\d+)")
    expect(
        "internal-rpc:engine-control-url",
        _port(
            drift.read(root, "engine/config/defaults.toml"),
            r'control_url = "http://internal-rpc:(\d+)"',
        ),
        rpc,
        "defaults.toml control_url",
    )
    expect("expose:engine", _expose(root, "engine/Dockerfile.prod"), {http, grpc}, "engine EXPOSE")
    api = _expose(root, "backend/Dockerfile.prod")
    expect("expose:backend-lite", _expose(root, "backend/Dockerfile.lite"), api, "lite EXPOSE")
    expect("expose:frontend", _expose(root, "frontend/Dockerfile.prod"), api, "frontend EXPOSE")
    expect(
        "backend:location",
        _port(
            drift.read(root, "backend/app/engine_client/location.py"),
            r'DEFAULT_URL: Final = "http://ot-engine:(\d+)"',
        ),
        {http},
        "location.py DEFAULT_URL",
    )
    expect(
        "backend:grpc-default",
        _port(
            drift.read(root, "backend/app/engine_client/admin_status.py"),
            r"(?m)^DEFAULT_GRPC_PORT = (\d+)",
        ),
        {grpc},
        "admin_status.py",
    )
    compose_urls: set[int] = set()
    for rel in drift.compose_files(root):
        text = drift.read(root, rel)
        compose_urls |= _port(
            text, r"(?:OT_ENGINE_URL=|ADVERTISE_URL: )http://ot-engine[a-z-]*:(\d+)"
        )
    expect("compose:engine-url", compose_urls, {http}, "OT_ENGINE_URL and ADVERTISE_URL")
    expect(
        "compose:internal-rpc-healthcheck",
        _port(
            drift.read(root, "docker-compose.yml"), r"create_connection\(\('127\.0\.0\.1', (\d+)\)"
        ),
        rpc,
        "healthcheck",
    )
    for rel in NGINX:
        text = drift.read(root, rel)
        expect(
            f"nginx:{rel}:engine",
            _port(text, r"ot-engine[a-z-]*(?:\$\{OT_UPSTREAM_SUFFIX\})?:(\d+);"),
            {http},
            "engine upstreams",
        )
        if rel == "scripts/ops/pki/nginx-pki-dev.conf":
            continue  # host-network nginx: its backend is 127.0.0.1, not a container port
        expect(
            f"nginx:{rel}:backend",
            _port(text, r"proxy_pass http://backend:(\d+)"),
            api,
            "backend proxy_pass",
        )
    vite = drift.read(root, "frontend/vite.config.ts")
    expect(
        "vite:engine",
        _port(vite, r"http://(?:ot-engine|\$\{name\}):(\d+)"),
        {http},
        "vite engine proxy",
    )
    expect("vite:backend", _port(vite, r"http://backend:(\d+)"), api, "vite backend proxy")
    prom = drift.read(root, "deploy/monitoring/prometheus/prometheus.yml")
    expect("prometheus:backend", _port(prom, r"- backend:(\d+)"), api, "backend scrape target")
    mapped = {c for _f, svc, _v, _d, c in drift.published_ports(root) if svc == "backend"}
    expect("compose:backend-port", mapped, api, "backend ports: container side")
    return out


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    planted_copy: Path = drift.copy_files(
        ROOT,
        tmp_path,
        [*drift.compose_files(ROOT), "deploy/compose/overlays.tsv", "docker-compose.yml", *FILES],
    )
    return planted_copy


def test_every_container_port_agrees_with_its_source() -> None:
    drift.assert_known_drift(findings(ROOT), KNOWN_DRIFT)


@pytest.mark.parametrize(
    ("rel", "old", "new", "key"),
    [
        (
            "frontend/nginx.conf",
            "ot-engine-b ot-engine-b${OT_UPSTREAM_SUFFIX}:8710;",
            "ot-engine-b ot-engine-b${OT_UPSTREAM_SUFFIX}:8711;",
            "nginx:frontend/nginx.conf:engine",
        ),
        (
            "nginx/site.conf.template",
            "proxy_pass http://backend:8080/api/ws;",
            "proxy_pass http://backend:8081/api/ws;",
            "nginx:nginx/site.conf.template:backend",
        ),
        (
            "backend/app/engine_client/location.py",
            "ot-engine:8710",
            "ot-engine:8712",
            "backend:location",
        ),
        (
            "backend/app/engine_client/admin_status.py",
            "DEFAULT_GRPC_PORT = 8711",
            "DEFAULT_GRPC_PORT = 8712",
            "backend:grpc-default",
        ),
        ("engine/Dockerfile.prod", "EXPOSE 8710 8711", "EXPOSE 8710 8712", "expose:engine"),
        (
            "frontend/vite.config.ts",
            "target: 'http://ot-engine:8710'",
            "target: 'http://ot-engine:8799'",
            "vite:engine",
        ),
        (
            "backend/app/internal_rpc/server.py",
            "PORT = 8720",
            "PORT = 8721",
            "compose:internal-rpc-healthcheck",
        ),
        (
            "docker-compose.yml",
            "OT_ENGINE_URL=http://ot-engine:8710",
            "OT_ENGINE_URL=http://ot-engine:8720",
            "compose:engine-url",
        ),
        (
            "deploy/monitoring/prometheus/prometheus.yml",
            "- backend:8080",
            "- backend:8081",
            "prometheus:backend",
        ),
    ],
)
def test_a_planted_port_difference_is_reported(
    tree: Path, rel: str, old: str, new: str, key: str
) -> None:
    assert findings(tree) == {}
    drift.plant(tree, rel, old, new)
    assert key in findings(tree)
