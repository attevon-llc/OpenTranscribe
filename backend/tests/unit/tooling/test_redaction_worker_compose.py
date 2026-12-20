"""The redaction worker loads no model, reserves no GPU, and reaches the engine.

Since v0.8.0 (RF-R1) PII analysis and toxicity run in the engine (``Text.DetectPii``,
``Text.Classify``); ``celery-redaction`` orchestrates. What the compose files and the env
template say about that worker must match: no GPU reservation, none of the device knobs the
deleted ``redaction/device.py`` read, no model caches, and the engine's URL and secret like
every other engine caller.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[4]
GONE = (
    "REDACTION_DEVICE",
    "REDACTION_MIN_FREE_VRAM_GB",
    "REDACTION_GPU_DEVICE_ID",
    "REDACTION_TORCH_THREADS",
    "REDACTION_PII_WORKERS",
)


def _services(name: str) -> dict[str, Any]:
    services: dict[str, Any] = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))["services"]
    return services


def _env(service: dict[str, Any]) -> dict[str, str]:
    raw = service.get("environment") or []
    if isinstance(raw, dict):
        return {k: str(v) for k, v in raw.items()}
    return dict(item.split("=", 1) for item in raw)


def test_the_engine_gpu_overlay_reserves_no_card_for_the_redaction_worker():
    assert "celery-redaction" not in _services("deploy/compose/docker-compose.engine-gpu.yml")


def test_the_base_worker_carries_no_device_or_model_knob():
    worker = _services("docker-compose.yml")["celery-redaction"]
    env = _env(worker)
    assert not set(GONE) & set(env), sorted(set(GONE) & set(env))
    assert "OMP_NUM_THREADS" not in env, "no torch in this worker to cap"
    mounts = " ".join(str(v) for v in worker.get("volumes", []))
    assert ".cache/huggingface" not in mounts and ".cache/torch" not in mounts, mounts


def test_the_base_file_hands_the_redaction_worker_the_engine():
    env = _env(_services("docker-compose.yml")["celery-redaction"])
    assert env["OT_ENGINE_URL"] == "http://ot-engine:8710"
    assert env["OT_ENGINE_INTERNAL_SECRET_FILE"] == "/run/secrets/ot_engine_internal_secret"


def test_the_env_template_lists_none_of_the_removed_knobs():
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    listed = [name for name in GONE if f"{name}=" in template]
    assert not listed, listed
