"""Every celery worker that can serve the diarization queues must reach the engine, or be
explicitly exempt (issue #655, carried to the v0.8.0 engine).

``docker-compose.yml`` gives each worker that hands the engine a WAV ``DIAR_NATIVE_URL``
(``http://ot-engine:8710``) and ``DIAR_NATIVE_SHARED_DIR`` (the ``diar/`` namespace of the
``pipeline_scratch`` volume). That list is hand-maintained per service, and issue #655 found the
sidecar overlay that used to carry it silently missing three of the four workers that can run a
GPU diarization task: under ``--gpu-scale`` the default worker is scaled to 0 and the work runs
on ``celery-worker-gpu-scaled``. The workers are derived from the queues their commands consume, so a new diarize-capable worker
fails here until it is wired.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
BASE = REPO_ROOT / "docker-compose.yml"
ENGINE_URL = "DIAR_NATIVE_URL=http://ot-engine:8710"

#: Compose files whose services are scanned for a celery worker command that
#: consumes a GPU/diarization queue. Overlays that only patch an *existing*
#: service's image/build do not introduce a new service name and are not listed.
SCANNED_COMPOSE_FILES = [
    "docker-compose.yml",
    "docker-compose.gpu-scale.yml",
]

#: A celery `-Q` queue name counts as diarization-capable if a diarize task can land on it.
DIARIZE_CAPABLE_QUEUES = {"gpu"}

QUEUE_FLAG_RE = re.compile(r"-Q\s+(\S+)")


def _load_compose(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        # yaml.safe_load is untyped and returns Any; naming the type here keeps every
        # downstream key access checked instead of widening the whole caller to Any.
        loaded: dict = yaml.safe_load(f)
    return loaded


def _diarize_capable_services() -> set[str]:
    """Every service across the scanned compose files whose `command` consumes
    a diarize-capable queue."""
    services: set[str] = set()
    for rel in SCANNED_COMPOSE_FILES:
        path = REPO_ROOT / rel
        assert path.is_file(), f"expected compose file not found: {path}"
        doc = _load_compose(path)
        for name, spec in (doc.get("services") or {}).items():
            command = spec.get("command")
            if not isinstance(command, str):
                continue
            match = QUEUE_FLAG_RE.search(command)
            if not match:
                continue
            queues = set(match.group(1).split(","))
            if queues & DIARIZE_CAPABLE_QUEUES:
                services.add(name)
    return services


def _engine_wired_services() -> set[str]:
    """Services of docker-compose.yml that reach the engine AND share its handoff directory."""
    doc = _load_compose(BASE)
    wired = set()
    for name, spec in (doc.get("services") or {}).items():
        env = spec.get("environment") or []
        env_text = "\n".join(env) if isinstance(env, list) else str(env)
        if ENGINE_URL in env_text and "DIAR_NATIVE_SHARED_DIR=" in env_text:
            wired.add(name)
    return wired


def test_every_diarize_capable_worker_is_wired_or_exempt():
    diarize_capable = _diarize_capable_services()
    patched = _engine_wired_services()

    assert diarize_capable, (
        "no diarize-capable celery worker was found at all — the queue-name "
        "regex or SCANNED_COMPOSE_FILES list is stale, this must not silently "
        "pass with zero matches"
    )

    unwired = diarize_capable - patched
    assert not unwired, (
        f"these celery workers can run a diarize-capable queue "
        f"({sorted(unwired)}) but docker-compose.yml does not give them the "
        f"engine URL and the shared handoff directory "
        f"(issue #655)"
    )
