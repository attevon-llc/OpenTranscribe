"""``opentr.sh rebuild-backend`` keeps the deployment's overlays and the engine's wiring.

``rebuild-backend`` assembles its own compose chain (base + dev override + GPU + NAS) and
recreates only the backend-image services with ``--no-deps``. Before v0.8.0 the diar-native
sidecar overlay was the file most easily dropped from that chain, which silently sent
diarization back to in-process PyAnnote. The engine now lives in ``docker-compose.yml`` itself,
so its URL and secret are on every rebuilt worker by construction
(``test_engine_in_every_default_chain.py``); what this file still guards is the rest of the
rebuild chain: the NAS overlay, the backend's own ``/models`` bind source, and that a rebuild
never recreates the engine (its own image, and a CUDA process).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENTR = REPO_ROOT / "opentr.sh"
COMMON = REPO_ROOT / "scripts" / "lib" / "common.sh"

pytestmark = pytest.mark.skipif(
    not OPENTR.exists(), reason="opentr.sh not present in this checkout"
)

BASE = "docker-compose.yml"
OVERRIDE = "deploy/compose/dev/docker-compose.dev.yml"

#: Overlays a dev checkout has on disk. Only their presence matters here.
OVERLAYS = (
    BASE,
    OVERRIDE,
    "deploy/compose/docker-compose.gpu.yml",
    "deploy/compose/docker-compose.nas.yml",
)

#: `docker` stand-in: records every invocation and the environment compose would interpolate.
DOCKER_STUB = r"""#!/bin/bash
printf 'ARGV: %s\n' "$*" >> "$OT_DOCKER_LOG"
case "$1" in
  info) echo "Runtimes: runc" ;;
  compose)
    printf 'ENV: DIAR_NATIVE_MODELS_DIR=%s\n' "${DIAR_NATIVE_MODELS_DIR:-<unset>}" >> "$OT_DOCKER_LOG"
    printf 'ENV: OT_ENGINE_SECRET_FILE=%s\n' "${OT_ENGINE_SECRET_FILE:-<unset>}" >> "$OT_DOCKER_LOG"
    ;;
esac
exit 0
"""

#: No GPU on the test host, whatever the real host has: keeps the chain deterministic.
NVIDIA_SMI_STUB = "#!/bin/bash\nexit 1\n"

CHECKOUT_DIR_NAME = "some-ot-checkout"


@pytest.fixture(autouse=True)
def _no_inherited_compose_project(monkeypatch):
    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)


def _make_checkout(tmp_path: Path) -> Path:
    """A directory shaped like a dev checkout, with the real script and libraries in it."""
    checkout = tmp_path / CHECKOUT_DIR_NAME
    (checkout / "scripts" / "lib").mkdir(parents=True)
    for name in OVERLAYS:
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text("services: {}\n", encoding="utf-8")
    (checkout / "VERSION").write_text("0.0.0-test\n", encoding="utf-8")
    # opentr.sh reads each overlay's file from the table at run time.
    table = Path("deploy/compose/overlays.tsv")
    (checkout / table).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / table, checkout / table)
    shutil.copy2(OPENTR, checkout / "opentr.sh")
    (checkout / "opentr.sh").chmod(0o755)
    shutil.copy2(COMMON, checkout / "scripts" / "lib" / "common.sh")
    for entry in COMMON.parent.iterdir():
        if entry.name != "common.sh":
            (checkout / "scripts" / "lib" / entry.name).symlink_to(entry)
    for entry in COMMON.parent.parent.iterdir():
        if entry.name != "lib":
            (checkout / "scripts" / entry.name).symlink_to(entry)
    return checkout


def _run(
    tmp_path: Path,
    args: list[str],
    *,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, list[str]]:
    """Run ``./opentr.sh <args>`` in a sandbox. Returns (stdout, docker-stub log lines)."""
    checkout = _make_checkout(tmp_path)
    bin_dir = tmp_path / "stubbin"
    bin_dir.mkdir()
    for name, body in (("docker", DOCKER_STUB), ("nvidia-smi", NVIDIA_SMI_STUB)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path),
        "OT_DOCKER_LOG": str(log),
        **(extra_env or {}),
    }
    proc = subprocess.run(
        ["./opentr.sh", *args],
        cwd=str(checkout),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert proc.returncode == 0, (
        f"./opentr.sh {' '.join(args)} exited {proc.returncode}\n"
        f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
    )
    return proc.stdout, log.read_text(encoding="utf-8").splitlines()


def _up_command(docker_log: list[str]) -> str:
    """The single ``compose ... up -d --build --no-deps <services>`` line rebuild runs."""
    ups = [
        line
        for line in docker_log
        if line.startswith("ARGV: compose ") and " up -d --build --no-deps" in line
    ]
    assert len(ups) == 1, f"expected exactly one rebuild `up`, got {ups}"
    return ups[0]


def _chain(command: str) -> list[str]:
    return re.findall(r"-f\s+(\S+)", command)


def test_rebuild_backend_on_a_cpu_host_uses_the_base_and_dev_files_only(tmp_path: Path):
    _, docker_log = _run(tmp_path, ["rebuild-backend"])
    assert _chain(_up_command(docker_log)) == [BASE, OVERRIDE]


def test_rebuild_backend_never_recreates_the_engine(tmp_path: Path):
    """`up -d --no-deps <explicit services>`: the engine is its own image and a CUDA process,
    so a Python-side rebuild must neither restart it nor pay its model load again."""
    _, docker_log = _run(tmp_path, ["rebuild-backend"])
    command = _up_command(docker_log)
    services = command.split("--no-deps", 1)[1].split()
    assert "ot-engine" not in services, services
    assert "celery-worker" in services, services


def test_rebuild_backend_hands_compose_the_engine_secret_path(tmp_path: Path):
    """The recreated workers mount the secret, so the rebuild exports its path (and makes it)."""
    _, docker_log = _run(tmp_path, ["rebuild-backend"])
    assert "ENV: OT_ENGINE_SECRET_FILE=./secrets/ot_engine_internal_secret" in docker_log
    secret = tmp_path / CHECKOUT_DIR_NAME / "secrets" / "ot_engine_internal_secret"
    assert re.fullmatch(r"[0-9a-f]{64}", secret.read_text(encoding="utf-8"))


def test_rebuild_backend_exports_no_backend_models_dir(tmp_path: Path):
    """The backend has no /models export bind any more (the engine reads `models/engine`), so the
    rebuild must not resolve or export a diar-native models directory."""
    _, docker_log = _run(
        tmp_path,
        ["rebuild-backend"],
        extra_env={"MODEL_CACHE_DIR": str(tmp_path / CHECKOUT_DIR_NAME / "models")},
    )
    assert "ENV: DIAR_NATIVE_MODELS_DIR=<unset>" in docker_log, docker_log


def test_rebuild_backend_still_honours_the_nas_overlay(tmp_path: Path):
    _, docker_log = _run(
        tmp_path,
        ["rebuild-backend", "--nas"],
        extra_env={"MINIO_NAS_PATH": str(tmp_path)},
    )
    assert "deploy/compose/docker-compose.nas.yml" in _chain(_up_command(docker_log))
