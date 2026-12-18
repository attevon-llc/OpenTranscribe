"""Issue #660: `celery-cpu-worker` must be an accounted-for consumer of the engine, not silently
absent from any wiring inventory.

`test_engine_wiring_reaches_every_diarize_worker.py` (#655) enumerates workers that can run a
*diarization* queue and checks they carry ``OT_ENGINE_URL``. That inventory is deliberately not
extended here: speaker-EMBEDDING extraction (``extract_speaker_embeddings``, issue #571) routes to
``CeleryQueues.CPU`` — NOT the `gpu`/`gpu-transcribe`/`gpu-diarize` queues #655 tracks. A scan
for the diarize queues would (correctly) not list it and (incorrectly) read as "unwired".

This is the gist's misnamed service, corrected: `celery-embedding-worker`
(``-Q embedding``) is search-indexing (sentence-transformers), and has nothing
to do with speaker embeddings or the engine.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]

#: A celery `-Q` queue name counts as speaker-embedding-capable if
#: `extract_speaker_embeddings` (`app/core/celery.py`) can land on it.
EMBEDDING_CAPABLE_QUEUES = {"cpu"}

QUEUE_FLAG_RE = re.compile(r"-Q\s+(\S+)")

#: Speaker-embedding-capable services, each with the reason it is wired to the engine even
#: though it consumes none of the diarization queues.
EMBEDDING_WORKERS: dict[str, str] = {
    "celery-cpu-worker": (
        "extract_speaker_embeddings routes to CeleryQueues.CPU, served by "
        "celery-cpu-worker (`-Q cpu,utility,voiceprint-upgrade`). It reaches the "
        "engine through docker-compose.yml's OT_ENGINE_URL=http://ot-engine:8710 "
        "and the internal secret, like every worker. Under --lite this is the "
        "ONLY speaker-embedding-capable worker (issue #660); the gpu queue "
        "has zero consumers there (both GPU workers are replicas: 0)."
    ),
}


def _load_compose(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        loaded: dict = yaml.safe_load(f)
    return loaded


def _embedding_capable_services(compose_files: list[str]) -> set[str]:
    services: set[str] = set()
    for rel in compose_files:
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
            if queues & EMBEDDING_CAPABLE_QUEUES:
                services.add(name)
    return services


def test_every_speaker_embedding_capable_worker_is_listed_or_exempt():
    capable = _embedding_capable_services(["docker-compose.yml"])
    assert capable, (
        "no speaker-embedding-capable celery worker was found — the queue-name "
        "regex or the scanned compose file is stale; this must not silently "
        "pass with zero matches"
    )
    unlisted = capable - set(EMBEDDING_WORKERS)
    assert not unlisted, (
        f"these celery workers can run extract_speaker_embeddings "
        f"({sorted(unlisted)}) but are not accounted for in EMBEDDING_WORKERS — "
        f"under --lite this task has nowhere documented to reach the engine"
    )


def test_celery_cpu_worker_is_present_under_the_lite_overlay_too():
    """The service must still exist (re-imaged, not removed) once deploy/compose/docker-compose.lite.yml
    is layered on — the EMBEDDING_WORKERS claim is worthless if lite drops the service."""
    lite_doc = _load_compose(REPO_ROOT / "deploy/compose/docker-compose.lite.yml")
    assert "celery-cpu-worker" in (lite_doc.get("services") or {}), (
        "deploy/compose/docker-compose.lite.yml no longer re-images celery-cpu-worker — the "
        "worker that serves extract_speaker_embeddings under lite would be "
        "missing or running the full (non-lite) image"
    )
    cpu_worker_lite = lite_doc["services"]["celery-cpu-worker"]
    assert "-lite" in str(cpu_worker_lite.get("image", "")), (
        "celery-cpu-worker under deploy/compose/docker-compose.lite.yml must resolve to the "
        "lite image, not the full backend image"
    )


def test_this_inventory_would_catch_a_removed_entry():
    """Guard the guard: an unlisted embedding-capable worker must fail the assertion."""
    capable = _embedding_capable_services(["docker-compose.yml"])
    reachable_minus_cpu_worker = set(EMBEDDING_WORKERS) - {"celery-cpu-worker"}
    unlisted = capable - reachable_minus_cpu_worker
    assert "celery-cpu-worker" in unlisted, (
        "removing celery-cpu-worker from EMBEDDING_WORKERS did not surface it as "
        "unlisted — the detector cannot see this class of regression"
    )


def test_the_lite_worker_mounts_none_of_the_retired_scratch_volumes():
    """Load-bearing (#660): the lite embedding worker reaches the engine over the network and
    mounts no per-feature scratch volume; the retired `transcription-temp` volume must not come
    back onto it, which would imply (incorrectly) that lite diarizes."""
    base_doc = _load_compose(REPO_ROOT / "docker-compose.yml")
    lite_doc = _load_compose(REPO_ROOT / "deploy/compose/docker-compose.lite.yml")
    lite_cpu_worker = (lite_doc.get("services") or {}).get("celery-cpu-worker") or {}

    # deploy/compose/docker-compose.lite.yml does not declare a `volumes:` key for celery-cpu-worker
    # at all, so under compose's file-merge semantics the BASE service's `volumes:`
    # list stays in effect once `--lite` is layered on. Checking lite's own (absent)
    # `volumes:` key would compare against "" and pass vacuously, so guard that
    # assumption explicitly, then check the list that is ACTUALLY effective.
    assert "volumes" not in lite_cpu_worker, (
        "deploy/compose/docker-compose.lite.yml now declares its own `volumes:` for celery-cpu-worker "
        "— under compose merge semantics that list REPLACES (not appends to) the base "
        "service's, so this test must check lite's list directly, not base's"
    )
    effective_volumes = (base_doc.get("services") or {}).get("celery-cpu-worker", {}).get(
        "volumes"
    ) or []
    assert effective_volumes, (
        "celery-cpu-worker has no volumes at all in docker-compose.yml — the "
        "forbidden-mount check below would vacuously pass against an empty list"
    )
    assert "transcription-temp" not in "\n".join(effective_volumes), (
        "celery-cpu-worker mounts 'transcription-temp' (effective under --lite, since lite "
        "adds no volumes of its own)"
    )
