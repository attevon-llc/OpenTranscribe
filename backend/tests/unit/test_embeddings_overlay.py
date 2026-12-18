"""Static guards for the TEI (text-embeddings-inference) compose overlays.

``deploy/compose/services/docker-compose.embeddings.yml`` + ``docker-compose.embeddings-gpu-<slot>.yml`` are optional and
opt-in (``./opentr.sh start dev --with-embeddings[=<slots>]``). Nothing here starts a container; it
reads the YAML. The properties checked are the ones the v0.8.0 search plan (section 2.7) and the
repo's standing rules require and that fail silently if lost: a digest-pinned image, a pinned
model revision, a non-root user, a healthcheck, bounded resources, loopback-only ports, and a GPU
that is never a bare 0.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CPU = ROOT / "deploy/compose/services/docker-compose.embeddings.yml"
SLOTS = ("a", "b", "c")
GPU_FILES = {
    k: ROOT / f"deploy/compose/services/docker-compose.embeddings-gpu-{k}.yml" for k in SLOTS
}
TEI_SERVICES = tuple(f"text-embeddings-{k}" for k in SLOTS)


@pytest.fixture(scope="module")
def cpu() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(CPU.read_text(encoding="utf-8"))
    return loaded


@pytest.fixture(scope="module")
def gpu() -> dict[str, Any]:
    """The services of every per-slot GPU overlay, merged for the shared assertions."""
    services: dict[str, Any] = {}
    for path in GPU_FILES.values():
        services.update(yaml.safe_load(path.read_text(encoding="utf-8"))["services"])
    return {"services": services}


@pytest.mark.parametrize("service", TEI_SERVICES)
def test_image_is_pinned_by_digest(cpu, service):
    assert re.search(
        r"text-embeddings-inference:cpu-\d+\.\d+\.\d+@sha256:[0-9a-f]{64}\}$",
        cpu["services"][service]["image"],
    ), "a tag alone can move; the image must carry its digest"


@pytest.mark.parametrize("service", TEI_SERVICES)
def test_gpu_image_is_the_ampere_build_pinned_by_digest(gpu, service):
    image = gpu["services"][service]["image"]
    assert re.search(r"text-embeddings-inference:86-\d+\.\d+\.\d+@sha256:[0-9a-f]{64}\}$", image)


def test_cpu_and_gpu_images_pin_the_same_tei_version(cpu, gpu):
    cpu_ver = re.search(r":cpu-([\d.]+)@", cpu["services"]["text-embeddings-a"]["image"])
    gpu_ver = re.search(r":86-([\d.]+)@", gpu["services"]["text-embeddings-a"]["image"])
    assert cpu_ver and gpu_ver and cpu_ver.group(1) == gpu_ver.group(1)


@pytest.mark.parametrize("service", TEI_SERVICES)
def test_model_is_pinned_to_a_revision_and_fp32(cpu, service):
    command = [str(c) for c in cpu["services"][service]["command"]]
    assert "--revision" in command and "--model-id" in command
    revision = command[command.index("--revision") + 1]
    if service.endswith("-c"):  # no default model: the lib refuses an unpinned slot c
        assert revision == "${EMBEDDINGS_C_REVISION:-}"
    else:
        assert re.search(r"\$\{\w+:-[0-9a-f]{40}\}", revision), "revision must default to a sha"
    assert re.fullmatch(
        r"\$\{EMBEDDINGS_[ABC]_DTYPE:-float32\}", command[command.index("--dtype") + 1]
    )
    workers = command[command.index("--tokenization-workers") + 1]
    assert workers == "${EMBEDDINGS_TOKENIZATION_WORKERS:-2}", "TEI defaults to one per core"
    for flag, value in (
        ("--max-client-batch-size", "32"),
        ("--max-batch-tokens", "16384"),
        ("--max-concurrent-requests", "64"),
    ):
        assert command[command.index(flag) + 1] == value


@pytest.mark.parametrize("service", TEI_SERVICES)
def test_container_is_non_root_probed_and_bounded(cpu, service):
    svc = cpu["services"][service]
    assert svc["user"] == "${CONTAINER_UID_GID:-1000:999}"
    assert "/health" in " ".join(svc["healthcheck"]["test"])
    assert svc["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in svc["security_opt"]
    limits = svc["deploy"]["resources"]["limits"]
    assert limits["cpus"] and limits["memory"]
    slot = service[-1].upper()
    assert f"EMBEDDINGS_{slot}_MEM_LIMIT" in limits["memory"], "limit is derived per slot"
    # A non-root user cannot bind the image's default port 80.
    assert svc["environment"]["PORT"] == "8080"


@pytest.mark.parametrize("service", TEI_SERVICES)
def test_ports_are_loopback_only(cpu, service):
    ports = cpu["services"][service]["ports"]
    assert ports and all(p.startswith("127.0.0.1:") for p in ports)


@pytest.mark.parametrize("slot", SLOTS)
def test_every_slot_is_behind_its_own_profile(cpu, slot):
    assert cpu["services"][f"text-embeddings-{slot}"]["profiles"] == [f"embeddings-{slot}"]
    assert (
        "text-embeddings-next" not in cpu["services"] and "text-embeddings" not in cpu["services"]
    )


def test_each_slot_has_its_own_model_and_port_variables(cpu):
    for slot in SLOTS:
        svc = cpu["services"][f"text-embeddings-{slot}"]
        text = " ".join(str(c) for c in svc["command"]) + " ".join(svc["ports"])
        assert f"EMBEDDINGS_{slot.upper()}_MODEL_ID" in text
        assert f"EMBEDDINGS_{slot.upper()}_PORT" in text


def test_hf_cache_mount_is_offline_switchable(cpu):
    svc = cpu["services"]["text-embeddings-a"]
    assert any(v.endswith(":/hf:${EMBEDDINGS_CACHE_MODE:-rw}") for v in svc["volumes"])
    assert svc["environment"]["HF_HUB_OFFLINE"] == "${EMBEDDINGS_HF_OFFLINE:-0}"
    assert svc["environment"]["HUGGINGFACE_HUB_CACHE"] == "/hf/hub"


def test_the_overlay_points_the_app_at_the_sidecar(cpu):
    for service in ("backend", "celery-embedding-worker"):
        env = cpu["services"][service]["environment"]
        assert env["SEARCH_EMBEDDING_PROVIDER"] == "remote"
        assert "http://text-embeddings-a:8080" in env["SEARCH_EMBEDDING_REMOTE_URLS"]


@pytest.mark.parametrize("service", TEI_SERVICES)
def test_gpu_overlay_reserves_one_card_that_is_never_a_bare_zero(gpu, service):
    device = gpu["services"][service]["deploy"]["resources"]["reservations"]["devices"][0]
    assert device["driver"] == "nvidia"
    assert device["device_ids"] == ["${EMBEDDINGS_GPU_DEVICE_ID:-1}"]
    assert "CUDA_VISIBLE_DEVICES" not in gpu["services"][service]["environment"]


@pytest.mark.parametrize("slot", SLOTS)
def test_each_gpu_overlay_touches_only_its_own_slot(slot):
    """Placement is per slot by which files load; a file naming another slot would move it too."""
    loaded = yaml.safe_load(GPU_FILES[slot].read_text(encoding="utf-8"))
    assert set(loaded["services"]) == {f"text-embeddings-{slot}"}


@pytest.mark.parametrize("slot", SLOTS)
def test_gpu_overlay_declares_no_ports_or_names(slot):
    """They only augment the CPU overlay's services; ports/name stay in one place."""
    text = GPU_FILES[slot].read_text("utf-8")
    assert not re.search(r"^\s*(ports|container_name):", text, re.MULTILINE)
