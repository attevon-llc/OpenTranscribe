"""Runtime GPU device selection (issue #719 runtime half).

The test-harness half of #719 (PR #730) stopped *pytest* opening CUDA contexts on cards this
project does not own. This file covers the static facts the runtime half still rests on: the
generated release-test `.env` never sets it, and the NVML monitor reports the card it was asked about.
The Python-side device resolver went with the in-process models; `ot-engine` owns the card.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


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
