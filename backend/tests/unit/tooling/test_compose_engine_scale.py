"""``--gpu-scale``: one engine per card (``deploy/compose/docker-compose.engine-scale.yml``, ``lib/engine-scale.sh``).

Static checks of the overlay (each slot is its own engine on its own card with its own state,
and every engine client routes by the registry), then the launcher's choices, run in bash with
the card lookups stubbed.
"""

from __future__ import annotations

import os
import re
import subprocess
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
OVERLAY = "deploy/compose/docker-compose.engine-scale.yml"
SLOTS = ("b", "c", "d")


@cache
def _compose(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((REPO_ROOT / name).read_text())
    return data


def _services(name: str) -> dict[str, Any]:
    services: dict[str, Any] = _compose(name)["services"]
    return services


def _env_of(service: dict[str, Any]) -> dict[str, str]:
    env = service.get("environment") or {}
    if isinstance(env, dict):
        return {str(k): "" if v is None else str(v) for k, v in env.items()}
    pairs: dict[str, str] = {}
    for item in env:
        key, _, value = str(item).partition("=")
        pairs[key] = value
    return pairs


@pytest.mark.parametrize("slot", SLOTS)
def test_each_slot_is_an_engine_on_one_card_with_state_of_its_own(slot: str) -> None:
    name = f"ot-engine-{slot}"
    svc = _services(OVERLAY)[name]
    assert svc["extends"] == {"file": "docker-compose.yml", "service": "ot-engine"}
    assert svc["profiles"] == [name]
    assert "ports" not in svc and "container_name" not in svc
    devices = svc["deploy"]["resources"]["reservations"]["devices"]
    assert devices == [
        {
            "driver": "nvidia",
            "capabilities": ["gpu"],
            "device_ids": [f"${{ENGINE_GPU_{slot.upper()}_DEVICE_ID:-}}"],
        }
    ]
    env = _env_of(svc)
    assert env["OT_ENGINE__FLEET__ADVERTISE_URL"] == f"http://{name}:8710"
    assert env["OT_ENGINE__LIVE__ENGINE_NAME"] == name
    assert env["OT_ENGINE__GPU__DECLARED"] == f"${{ENGINE_GPU_{slot.upper()}_DECLARED:-}}"
    # Live slots come from the engine's configuration (profile, operator file), as for the
    # first engine: nothing here forces them to 0.
    assert not [k for k in env if k.startswith("OT_ENGINE__LIVE__MAX_")]
    targets = {
        v.split(":", 1)[1]: v.split(":", 1)[0] for v in svc["volumes"] if not v.endswith(":ro")
    }
    assert targets == {
        "/var/lib/ot-engine/spool": f"engine_spool_{slot}",
        "/scratch/playback": f"playback_cache_{slot}",
    }
    assert set(targets.values()) <= set(_compose(OVERLAY)["volumes"])


@pytest.mark.parametrize("slot", SLOTS)
def test_each_slot_reads_its_own_operator_file_and_tune_file(slot: str) -> None:
    """speakrs keys a tune file by the card, so engines on different cards must not share one.

    The engine reads the path from its configuration and speakrs from SPEAKRS_CUDA_TUNE_FILE
    (``ot-engine-diar`` warns when they differ); model tables cannot be set from the environment,
    so each slot gets an operator file, which an operator may replace per engine.
    """
    name = f"ot-engine-{slot}"
    svc = _services(OVERLAY)[name]
    assert svc["command"] == ["serve", "--operator-file", "/etc/ot-engine/slot.toml"]
    upper = slot.upper()
    default = f"./engine/config/slots/{name}.toml"
    assert (
        f"${{ENGINE_GPU_{upper}_OPERATOR_FILE:-{default}}}:/etc/ot-engine/slot.toml:ro"
        in (svc["volumes"])
    )
    tune = f"/models/engine/tune/speakrs-{name}.json"
    assert _env_of(svc)["SPEAKRS_CUDA_TUNE_FILE"] == tune
    assert f'tune_file = "{tune}"' in (REPO_ROOT / default).read_text(encoding="utf-8")


def test_no_two_engines_share_a_spool_or_a_playback_cache() -> None:
    base = _services("docker-compose.yml")["ot-engine"]["volumes"]
    sources = [
        v.split(":", 1)[0]
        for v in base
        if v.split(":")[1] in {"/var/lib/ot-engine/spool", "/scratch/playback"}
    ]
    for slot in SLOTS:
        volumes = _services(OVERLAY)[f"ot-engine-{slot}"]["volumes"]
        sources += [v.split(":", 1)[0] for v in volumes if not v.endswith(":ro")]
    assert len(sources) == 2 * (len(SLOTS) + 1)
    assert len(set(sources)) == len(sources)


def test_no_slot_defaults_to_a_card() -> None:
    ids = [
        str(device_id)
        for svc in _services(OVERLAY).values()
        for device in ((svc.get("deploy") or {}).get("resources") or {})
        .get("reservations", {})
        .get("devices", [])
        for device_id in device.get("device_ids", [])
    ]
    assert len(ids) == len(SLOTS)
    assert all(re.fullmatch(r"\$\{ENGINE_GPU_[BCD]_DEVICE_ID:-\}", i) for i in ids), ids


def test_the_first_engine_advertises_the_address_the_clients_use() -> None:
    first = _env_of(_services(OVERLAY)["ot-engine"])["OT_ENGINE__FLEET__ADVERTISE_URL"]
    urls = {
        _env_of(svc)["OT_ENGINE_URL"]
        for svc in _services("docker-compose.yml").values()
        if "OT_ENGINE_URL" in _env_of(svc)
    }
    assert urls == {first}


def test_the_base_engine_advertises_so_the_gpu_panel_has_a_record() -> None:
    """A single engine writes its registry record too (routing stays off without OT_ENGINE_FLEET);
    the admin GPU panel reads the engine's card from that record."""
    base = _env_of(_services("docker-compose.yml")["ot-engine"])
    assert base["OT_ENGINE__FLEET__ADVERTISE_URL"] == "http://ot-engine:8710"
    assert "OT_ENGINE__LIVE__REDIS_URL" in base


def test_every_engine_client_routes_by_the_registry() -> None:
    clients = sorted(
        name
        for name, svc in _services("docker-compose.yml").items()
        if "OT_ENGINE_URL" in _env_of(svc)
    )
    assert clients, "no service sets OT_ENGINE_URL"
    overlay = _services(OVERLAY)
    missing = [c for c in clients if _env_of(overlay.get(c, {})).get("OT_ENGINE_FLEET") != "true"]
    assert missing == []


def test_the_gpu_panel_reads_the_registry_not_a_card_list() -> None:
    """The panel's numbers come from each engine's registry record; the GPU overlay hands the cpu
    worker no card list and no device."""
    assert _services("deploy/compose/docker-compose.gpu.yml")["celery-cpu-worker"] == {}
    engine_gpu = _services("deploy/compose/docker-compose.engine-gpu.yml")["ot-engine"]
    reserved = engine_gpu["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"]
    assert reserved == ["${ENGINE_GPU_DEVICE_ID:-${GPU_DEVICE_ID:-0}}"]


# --- the launcher ------------------------------------------------------------------------------


def _configure(env: str) -> subprocess.CompletedProcess[str]:
    """Runs ``engine_scale_configure`` with the card identity stubbed; prints what it exported."""
    script = f"""
set -e
cd "{REPO_ROOT}"
source scripts/lib/engine-overlay.sh
source scripts/lib/engine-scale.sh
engine_export_card_identity() {{ export OT_ENGINE__GPU__DECLARED="pci-$1"; }}
export COMPOSE_FILES="-f docker-compose.yml" COMPOSE_PROFILES=gpu-scale DOCKER_RUNTIME=nvidia
{env}
engine_scale_configure 1>&2
echo "first=$ENGINE_GPU_DEVICE_ID b=${{ENGINE_GPU_B_DEVICE_ID:-}} b_pci=${{ENGINE_GPU_B_DECLARED:-}}"
echo "c=${{ENGINE_GPU_C_DEVICE_ID:-}} workers=${{GPU_SCALE_WORKERS:-}} image=${{OT_ENGINE_IMAGE:-}}"
echo "cards=${{ENGINE_GPU_CARDS:-}}"
echo "profiles=$COMPOSE_PROFILES"
echo "files=$COMPOSE_FILES"
"""
    # Only what the test sets: an OT_ENGINE_MAX_INFLIGHT or GPU_SCALE_WORKERS in the runner's
    # environment (a .env loaded by the suite) changed the derived worker count on wave D.
    clean = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=30, check=False, env=clean
    )


def test_without_the_flag_nothing_changes() -> None:
    out = _configure("unset GPU_SCALE_FLAG ENGINE_GPU_DEVICE_ID")
    assert out.returncode == 0, out.stderr
    assert "files=-f docker-compose.yml\n" in out.stdout
    assert "profiles=gpu-scale\n" in out.stdout


def test_the_default_cards_are_the_engine_card_then_the_scale_card() -> None:
    out = _configure(
        "GPU_SCALE_FLAG=--gpu-scale ENGINE_GPU_DEVICE_ID=1 GPU_SCALE_DEVICE_ID=2 OT_FORBIDDEN_GPUS=0"
    )
    assert out.returncode == 0, out.stderr
    assert "first=1 b=2 b_pci=pci-2\n" in out.stdout
    assert "c= workers=4 image=\n" in out.stdout
    assert "profiles=gpu-scale,ot-engine-b\n" in out.stdout
    assert out.stdout.endswith(
        "files=-f docker-compose.yml -f deploy/compose/docker-compose.gpu-scale.yml -f "
        "deploy/compose/docker-compose.engine-scale.yml\n"
    )


def test_listed_cards_are_deduplicated_and_an_explicit_worker_count_wins() -> None:
    out = _configure(
        "GPU_SCALE_FLAG=--gpu-scale ENGINE_GPU_DEVICE_IDS=2,1,2,3 GPU_SCALE_WORKERS=9 "
        "OT_FORBIDDEN_GPUS=0 ENVIRONMENT=prod OT_IMAGE_TAG=v9"
    )
    assert out.returncode == 0, out.stderr
    assert "first=2 b=1 b_pci=pci-1\n" in out.stdout
    assert "c=3 workers=9 image=davidamacey/opentranscribe-engine:v9\n" in out.stdout
    # The admin GPU panel reports these cards, one per engine, in engine order.
    assert "cards=2,1,3\n" in out.stdout
    assert "profiles=gpu-scale,ot-engine-b,ot-engine-c\n" in out.stdout


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ("ENGINE_GPU_DEVICE_IDS=1,0 OT_FORBIDDEN_GPUS=0", "OT_FORBIDDEN_GPUS"),
        ("ENGINE_GPU_DEVICE_IDS=1,2,3,4,5 OT_FORBIDDEN_GPUS=0", "at most 4 engines"),
        ("ENGINE_GPU_DEVICE_IDS=1,x OT_FORBIDDEN_GPUS=0", "expected host GPU indexes"),
        ("ENGINE_GPU_DEVICE_IDS=1,2 DOCKER_RUNTIME=", "NVIDIA container runtime"),
    ],
)
def test_a_card_list_the_engines_cannot_run_on_is_refused(env: str, message: str) -> None:
    out = _configure(f"GPU_SCALE_FLAG=--gpu-scale {env}")
    assert out.returncode == 2, out.stdout + out.stderr
    assert message in out.stderr
