"""Which compose services reserve an NVIDIA device, across every ``docker-compose*.yml``.

All model work runs in the engine, so no Python service opens a CUDA context. A reservation on a
Celery worker only pins a card (and hides it from the services that need it) for nothing.

* ``ot-engine`` reserves its one card (``deploy/compose/docker-compose.engine-gpu.yml``), and so does each
  further engine of ``--gpu-scale`` (``deploy/compose/docker-compose.engine-scale.yml``).
* The opt-in model servers (TEI embeddings, the local-LLM test overlay) reserve the card they
  serve from.
* No Python service reserves a device, ``utility`` included: the admin GPU panel reads each
  engine's card from the fleet registry (``system.update_gpu_stats``), not from ``nvidia-smi``.

A new overlay that reserves a device, or a worker that starts asking for ``gpu`` again, fails
here and has to be added to the table below with its reason.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.fixtures.compose_tree import compose_files

REPO_ROOT = Path(__file__).resolve().parents[4]

#: (file, service) -> the driver capabilities it reserves, with the reason it may.
EXPECTED: dict[tuple[str, str], tuple[str, ...]] = {
    ("deploy/compose/docker-compose.engine-gpu.yml", "ot-engine"): ("gpu",),
    # --gpu-scale: one more engine per listed card, each on the one card it serves.
    ("deploy/compose/docker-compose.engine-scale.yml", "ot-engine-b"): ("gpu",),
    ("deploy/compose/docker-compose.engine-scale.yml", "ot-engine-c"): ("gpu",),
    ("deploy/compose/docker-compose.engine-scale.yml", "ot-engine-d"): ("gpu",),
    ("deploy/compose/services/docker-compose.embeddings-gpu-a.yml", "text-embeddings-a"): ("gpu",),
    ("deploy/compose/services/docker-compose.embeddings-gpu-b.yml", "text-embeddings-b"): ("gpu",),
    ("deploy/compose/services/docker-compose.embeddings-gpu-c.yml", "text-embeddings-c"): ("gpu",),
    ("deploy/compose/dev/docker-compose.llm-test.yml", "llm-test-vllm"): ("gpu",),
    ("deploy/compose/dev/docker-compose.llm-test.yml", "llm-test-ollama"): ("gpu",),
}


def _reservations() -> dict[tuple[str, str], tuple[str, ...]]:
    found: dict[tuple[str, str], tuple[str, ...]] = {}
    for path in compose_files(REPO_ROOT):
        services = (yaml.safe_load(path.read_text()) or {}).get("services") or {}
        for name, service in services.items():
            devices = (
                ((service.get("deploy") or {}).get("resources") or {}).get("reservations") or {}
            ).get("devices") or []
            caps = sorted({cap for device in devices for cap in device.get("capabilities") or []})
            if caps:
                found[(path.relative_to(REPO_ROOT).as_posix(), name)] = tuple(caps)
    return found


def test_only_the_listed_services_reserve_a_device() -> None:
    assert _reservations() == EXPECTED


@pytest.mark.parametrize(
    "service", ["celery-worker", "celery-cpu-worker", "celery-worker-gpu-scaled"]
)
def test_no_python_worker_reserves_compute(service: str) -> None:
    offenders = {key: caps for key, caps in _reservations().items() if key[1] == service}
    assert not offenders, f"{service} runs no CUDA code and must not reserve a device"


def test_no_python_service_has_a_runtime_or_visible_devices_pin() -> None:
    """Only the engine services (and the opt-in model servers) pick the nvidia runtime or a card."""
    allowed = {name for _, name in EXPECTED}
    offenders: list[tuple[str, str]] = []
    for path in compose_files(REPO_ROOT):
        rel = path.relative_to(REPO_ROOT).as_posix()
        services = (yaml.safe_load(path.read_text()) or {}).get("services") or {}
        for name, service in services.items():
            env = service.get("environment") or []
            names = list(env) if isinstance(env, dict) else [str(i).split("=", 1)[0] for i in env]
            if name in allowed:
                continue
            if service.get("runtime") == "nvidia" or "NVIDIA_VISIBLE_DEVICES" in names:
                offenders.append((rel, name))
    assert not offenders


def test_scaled_worker_has_no_cuda_pin() -> None:
    """With no card reserved there is no device index 0 for ``CUDA_VISIBLE_DEVICES`` to name."""
    services = yaml.safe_load(
        (REPO_ROOT / "deploy/compose/docker-compose.gpu-scale.yml").read_text()
    )["services"]
    env = services["celery-worker-gpu-scaled"].get("environment") or []
    names = list(env) if isinstance(env, dict) else [str(item).split("=", 1)[0] for item in env]
    assert "CUDA_VISIBLE_DEVICES" not in names
