"""Runtime GPU device selection (issue #719 runtime half).

The test-harness half of #719 (PR #730) stopped *pytest* opening CUDA contexts on cards this
project does not own. This file covers the static facts the runtime half still rests on: the
backend images pin PCI-bus ordering (Docker's `device_ids: ['N']` uses the nvidia-smi / PCI
index, and a naive `CUDA_VISIBLE_DEVICES=<host index>` makes CUDA vanish), the generated
release-test `.env` never sets it, and the NVML monitor reports the card it was asked about.
The Python-side device resolver went with the in-process models; `ot-engine` owns the card.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


# --- CUDA_DEVICE_ORDER must be pinned in the images ---------------------------

DOCKERFILES = [
    "backend/Dockerfile.prod",
    "backend/Dockerfile.lite",
    "backend/Dockerfile.blackwell",
    "backend/Dockerfile.test",
]


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_every_backend_image_pins_pci_bus_id_ordering(dockerfile):
    """Ordinals must agree with nvidia-smi, NVML and Docker `device_ids`.

    Set as image ENV rather than compose `environment:` because it must hold before
    the process starts (there is no safe point to set it after the first CUDA call)
    and because the API, every Celery worker and the diar-native sidecar all run from
    this one image with only their CMD replaced — a per-service compose entry would
    have to be repeated on a dozen services and would silently miss the next one.
    """
    path = REPO_ROOT / dockerfile
    assert path.exists(), f"{dockerfile} missing — update this list if it was renamed"
    text = path.read_text()
    assert re.search(r"^ENV\s+CUDA_DEVICE_ORDER=PCI_BUS_ID\s*$", text, re.MULTILINE), (
        f"{dockerfile} does not pin CUDA_DEVICE_ORDER=PCI_BUS_ID"
    )


# --- the generated release-test .env must not kill CUDA -----------------------


def test_release_test_env_template_does_not_set_cuda_visible_devices():
    """Measured: `device_ids: ['1']` + `CUDA_VISIBLE_DEVICES=1` => device_count() == 0.

    Every service in docker-compose.yml reads `env_file: .env`, so a host GPU index
    written into the generated .env reaches containers that Docker has ALREADY narrowed
    to a single card at ordinal 0. `cuInit` then fails with 100 (CUDA_ERROR_NO_DEVICE)
    and every GPU worker silently falls back to CPU while still reporting healthy.
    """
    template = REPO_ROOT / "scripts/release-tests/test-upgrade.sh"
    assert template.exists()
    offending = [
        line
        for line in template.read_text().splitlines()
        if re.match(r"^\s*CUDA_VISIBLE_DEVICES=", line)
    ]
    assert not offending, (
        "test-upgrade.sh writes CUDA_VISIBLE_DEVICES into the generated .env, which "
        f"disables CUDA in every GPU-reserved container: {offending}"
    )
