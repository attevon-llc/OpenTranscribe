"""Live check of ``--gpu-scale``: one engine per card, each in the fleet registry, each routed to.

Against a stack started with ``./opentr.sh start dev --gpu-scale`` (GPU 1 + GPU 2 here), three
properties, each able to fail alone:

* every ``ot-engine*`` container of the project has exactly one ready, non-draining record in
  the Redis registry, and no two records share a gRPC target;
* the engines sit on different cards (the PCI bus id each container declares);
* the API's ``/metrics`` counts the same number of ready engines.

Run: ``cd backend && pytest -m "integration and multi_gpu" tests/integration/test_engine_fleet_live.py``
with ``REDIS_PORT``/``REDIS_PASSWORD``/``BACKEND_PORT`` of the stack under test (the gate exports
them).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.request

import pytest
import redis

from app.engine_client import fleet
from tests.fixtures.compose_project import compose_service_containers
from tests.fixtures.stack_preflight import stack_port

pytestmark = [pytest.mark.integration, pytest.mark.gpu, pytest.mark.multi_gpu]

ENGINE_SERVICES = ("ot-engine", "ot-engine-b", "ot-engine-c", "ot-engine-d")


def _engine_containers() -> list[str]:
    found = [c for s in ENGINE_SERVICES for c in compose_service_containers(s)]
    assert len(found) >= 2, f"--gpu-scale runs one engine per card; found {found}"
    return found


def _records() -> tuple[fleet.EngineRecord, ...]:
    client = redis.Redis(
        host=os.environ.get("REDIS_HOST", "localhost"),
        port=int(stack_port("REDIS_PORT") or 0),
        password=os.environ.get("REDIS_PASSWORD") or None,
        socket_timeout=5,
    )
    return fleet.read_registry(client)


def test_every_engine_is_registered_ready_once() -> None:
    engines = _engine_containers()
    records = _records()
    assert len(records) == len(engines), [r.grpc for r in records]
    assert all(r.ready and not r.draining for r in records), records
    assert len({r.grpc for r in records}) == len(records)


def test_the_engines_sit_on_different_cards() -> None:
    declared = []
    for container in _engine_containers():
        env = json.loads(
            subprocess.run(
                ["docker", "inspect", "--format", "{{json .Config.Env}}", container],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            ).stdout
        )
        values = [e.split("=", 1)[1] for e in env if e.startswith("OT_ENGINE__GPU__DECLARED=")]
        assert values and values[0], f"{container} declares no card"
        declared.append(values[0])
    assert len(set(declared)) == len(declared), declared


def test_the_api_reports_the_ready_engines() -> None:
    engines = _engine_containers()
    port = stack_port("BACKEND_PORT") or 0
    with urllib.request.urlopen(f"http://localhost:{port}/metrics", timeout=10) as reply:
        page = reply.read().decode()
    match = re.search(r'^ot_dispatch_engines\{state="ready"\} (\S+)$', page, re.MULTILINE)
    assert match is not None, "the API publishes no fleet gauges"
    assert float(match.group(1)) == len(engines)
