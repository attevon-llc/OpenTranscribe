"""The generated prod .env (et_write_prod_env) is accepted by the backend's own hardened-boot check.

The 2026-12-20 pipeline run's leg 2d started the right image and the backend then refused to boot
(``Insecure FLOWER_PASSWORD``): a prod chain needs strong secrets and no shell export reaches the
containers. This runs the REAL ``_validate_production_secrets`` in a clean interpreter against the
env file the generator writes, and against the same file with one value made insecure.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.tooling._pipeline_pkg import ROOT

TEMPLATE_LIB = ROOT / "scripts/release-tests/lib/env-template.sh"
BACKEND = ROOT / "backend"

_CHECK = (
    "from app.core.startup_validation import _validate_production_secrets as check\n"
    "check()\n"
    "print('ok')\n"
)


def _generate(dest: Path, example: Path | None = None) -> dict[str, str]:
    """Run the shell generator on .env.example and parse the file it wrote."""
    src = example or ROOT / ".env.example"
    subprocess.run(
        ["bash", "-c", f'source "{TEMPLATE_LIB}" && et_write_prod_env "{src}" "{dest}"'],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return _parse(dest)


def _parse(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            out[key] = value
    return out


def _boot_check(values: dict[str, str], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """What the container sees: the .env values as environment, nothing from the caller's environment.

    Runs in a directory with no ``.env`` of its own: Settings reads ``./.env`` too and treats an empty
    variable as unset, so a stray file would fill in the value a case blanked.
    """
    workdir = tmp_path / "cwd"
    workdir.mkdir(exist_ok=True)
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(BACKEND),
        "PYTHONWARNINGS": "ignore",
        # Settings creates its working directories at import; the container's /app is not on this host.
        "DATA_DIR": str(tmp_path / "data"),
        "MODELS_DIR": str(tmp_path / "models"),
        "TEMP_DIR": str(tmp_path / "temp"),
        **values,
    }
    return subprocess.run(
        [sys.executable, "-c", _CHECK],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_the_generated_env_boots_the_hardened_backend(tmp_path: Path) -> None:
    values = _generate(tmp_path / "generated.env")
    assert values["ENVIRONMENT"] == "production"
    res = _boot_check(values, tmp_path)
    assert res.returncode == 0 and "ok" in res.stdout, res.stderr[-800:]


def test_the_untouched_template_is_refused(tmp_path: Path) -> None:
    """Must fail: the CHANGE_ME placeholders are exactly what the generator exists to replace."""
    values = _parse(ROOT / ".env.example")
    values["ENVIRONMENT"] = "production"
    res = _boot_check(values, tmp_path)
    assert res.returncode != 0 and "Insecure" in res.stderr + res.stdout


@pytest.mark.parametrize(
    ("key", "bad", "refusal"),
    [
        ("FLOWER_PASSWORD", "flower", "Insecure FLOWER_PASSWORD"),
        ("FLOWER_PASSWORD", "", "Insecure FLOWER_PASSWORD"),
        ("REDIS_PASSWORD", "", "REDIS_PASSWORD is required"),
        ("JWT_SECRET_KEY", "changeme", "Insecure JWT_SECRET_KEY"),
        ("ENCRYPTION_KEY", "CHANGE_ME_x", "Insecure ENCRYPTION_KEY"),
        ("MINIO_KMS_AUTO_ENCRYPTION", "off", "MINIO_KMS_AUTO_ENCRYPTION must be on"),
    ],
)
def test_one_insecure_value_is_refused_by_name(
    tmp_path: Path, key: str, bad: str, refusal: str
) -> None:
    """Must fail: each variable the generator covers is one the validator really checks."""
    values = _generate(tmp_path / "generated.env")
    values[key] = bad
    res = _boot_check(values, tmp_path)
    assert res.returncode != 0 and refusal in res.stderr, res.stderr[-800:]
