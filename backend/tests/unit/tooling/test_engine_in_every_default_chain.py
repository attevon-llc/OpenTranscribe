"""The engine is in every default deployment, and nothing can fall back to a Python pipeline.

v0.8.0 owner decision (2026-12-06): the Rust engine (``ot-engine``) is the only processing path
and part of the DEFAULT stack. No flag turns it on. Each chain below is the one the real
``opentr.sh`` resolves with ``--dry-run`` (``docker`` and ``nvidia-smi`` stubbed); the chain is
then merged by the real ``docker compose config``, which reads files and starts nothing. Every
resolved chain must:

* run ``ot-engine`` and no diarization sidecar (no service or compose file named ``diar*``);
* hand the backend and every Celery worker ``OT_ENGINE_URL=http://ot-engine:8710`` and the
  internal secret file, so ``engine_client.client.engine_registered()`` is true wherever a
  task can run (an unregistered engine is how a task used to fall back to in-process code);
* reserve the engine's card only on a GPU chain that is not lite (lite is the cpu profile).
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.fixtures.compose_tree import copy_compose_files
from tests.unit.tooling._opentr_source import opentr_text
from tests.unit.tooling._opentr_stubbed import make_port_probe

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
DOCKER = shutil.which("docker")
ENGINE_URL = "http://ot-engine:8710"
SECRET_PATH = "/run/secrets/ot_engine_internal_secret"

#: name -> (opentr.sh start arguments, the host has the nvidia runtime)
CHAINS: dict[str, tuple[tuple[str, ...], bool]] = {
    "dev": (("dev",), False),
    "dev-gpu": (("dev", "--gpu-device", "1"), True),
    "prod": (("prod",), False),
    "prod-gpu": (("prod", "--gpu-device", "1"), True),
    "prod-build": (("prod", "--build"), True),
    "lite": (("prod", "--lite"), True),
    "gpu-scale": (("dev", "--gpu-scale", "--gpu-device", "1"), True),
    "fresh": (("dev", "--fresh", "enginedefault", "--port-offset", "800"), True),
}

#: Services that never run a task and never call the engine.
NOT_A_WORKER = {"celery-beat", "flower"}


def _scratch(tmp_path: Path, *, nvidia: bool) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "scripts").symlink_to(ROOT / "scripts")
    (root / "engine").symlink_to(ROOT / "engine")
    copy_compose_files(ROOT, root)
    shutil.copy(ROOT / "opentr.sh", root / "opentr.sh")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    runtimes = "Runtimes: io.containerd.runc.v2 nvidia runc" if nvidia else ""
    docker = bindir / "docker"
    docker.write_text(f'#!/bin/bash\nif [ "$1" = info ]; then echo "{runtimes}"; fi\nexit 0\n')
    smi = bindir / "nvidia-smi"
    smi.write_text("#!/bin/bash\n" + ('echo "8.6"\n' if nvidia else "exit 1\n"))
    for tool in (docker, smi):
        tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "OPENTR_NO_ENV_LINK": "1",
        "OT_PORT_PROBE": str(make_port_probe(tmp_path, busy=False)),
    }
    return root, env


def _chain(tmp_path: Path, name: str) -> tuple[Path, list[str], str]:
    args, nvidia = CHAINS[name]
    root, env = _scratch(tmp_path, nvidia=nvidia)
    out = subprocess.run(
        ["bash", "opentr.sh", "start", *args, "--dry-run"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    files = re.findall(
        r"^\s+- ((?:deploy/compose/(?:\w+/)?)?docker-compose[\w.-]*\.yml)$",
        out.stdout,
        re.MULTILINE,
    )
    assert files and files[0] == "docker-compose.yml", out.stdout
    return root, files, out.stdout


def _launcher_card(stdout: str) -> str | None:
    """The engine card the launcher itself resolved (its `--dry-run` reservations line)."""
    found = re.search(r"\bENGINE_GPU_DEVICE_ID=(\d+)\b", stdout)
    return found.group(1) if found else None


def _resolve(root: Path, files: list[str], card: str | None = None) -> dict[str, Any]:
    assert DOCKER is not None
    args = [DOCKER, "compose", "--env-file", os.devnull]
    for f in files:
        args += ["-f", f]
    args += ["--profile", "*", "config"]
    env = {k: v for k, v in os.environ.items() if k != "COMPOSE_PROJECT_NAME"}
    if card is not None:
        # The launcher exports its card before compose runs; the shipped compose default is 0.
        env["ENGINE_GPU_DEVICE_ID"] = card
    env["FLOWER_PASSWORD"] = "rendered-test-value"  # the prod overlay refuses to render without it
    result = subprocess.run(
        args, cwd=root, env=env, capture_output=True, text=True, timeout=120, check=False
    )
    assert result.returncode == 0, result.stderr
    services: dict[str, Any] = yaml.safe_load(result.stdout)["services"]
    return services


def _env(service: dict[str, Any]) -> dict[str, str]:
    raw = service.get("environment") or {}
    if isinstance(raw, list):
        return {item.partition("=")[0]: item.partition("=")[2] for item in raw}
    return {k: str(v) for k, v in raw.items()}


def _workers(services: dict[str, Any]) -> list[str]:
    return sorted(
        n for n in services if (n == "backend" or n.startswith("celery-")) and n not in NOT_A_WORKER
    )


def _engine_gaps(services: dict[str, Any]) -> list[str]:
    """Everything that would leave a task without the engine, as readable lines."""
    gaps = [] if "ot-engine" in services else ["no ot-engine service"]
    gaps += [f"{n} is a diarization sidecar" for n in services if "diar" in n]
    for name in _workers(services):
        env = _env(services[name])
        if env.get("OT_ENGINE_URL") != ENGINE_URL:
            gaps.append(f"{name}: OT_ENGINE_URL={env.get('OT_ENGINE_URL')!r}")
        if env.get("OT_ENGINE_INTERNAL_SECRET_FILE") != SECRET_PATH:
            gaps.append(f"{name}: no OT_ENGINE_INTERNAL_SECRET_FILE")
        if "ot_engine_internal_secret" not in {
            s if isinstance(s, str) else s.get("source") for s in services[name].get("secrets", [])
        }:
            gaps.append(f"{name}: the secret is not mounted")
    return gaps


def _reserves_a_device(service: dict[str, Any]) -> bool:
    reservations = (service.get("deploy") or {}).get("resources", {}).get("reservations", {})
    return bool(reservations.get("devices"))


@pytest.mark.skipif(DOCKER is None, reason="docker CLI not present")
@pytest.mark.parametrize("name", sorted(CHAINS))
def test_every_default_chain_runs_the_engine_and_no_sidecar(tmp_path: Path, name: str) -> None:
    root, files, stdout = _chain(tmp_path, name)
    assert not [f for f in files if "diar" in f], files
    assert "deploy/compose/dev/docker-compose.engine-operator.yml" not in files, (
        "the sweep file is never automatic"
    )
    services = _resolve(root, files, _launcher_card(stdout))
    assert len(_workers(services)) >= 6, sorted(services)
    assert _engine_gaps(services) == []
    engine = services["ot-engine"]
    gpu = CHAINS[name][1] and name != "lite"
    assert _reserves_a_device(engine) is gpu, (name, files)
    profile = _env(engine)["OT_ENGINE__GPU__PROFILE"]
    assert profile == ("auto" if gpu else "cpu"), (name, profile)
    if gpu:
        devices = engine["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"]
        assert _launcher_card(stdout) == "1", stdout
        assert devices == ["1"], devices
        assert "ENGINE_GPU_DEVICE_ID" not in stdout or "ENGINE_GPU_DEVICE_ID=0" not in stdout


def test_the_gap_check_would_notice_a_missing_engine_and_a_sidecar() -> None:
    """Must-fire control: the assertion above cannot pass because it never looks."""
    planted = {
        "diar-sidecar": {},
        "backend": {"environment": {"OT_ENGINE_URL": "http://diar-sidecar:8710"}},
        "celery-worker": {
            "environment": {"OT_ENGINE_URL": ENGINE_URL},
            "secrets": [{"source": "ot_engine_internal_secret"}],
        },
    }
    assert _engine_gaps(planted) == [
        "no ot-engine service",
        "diar-sidecar is a diarization sidecar",
        "backend: OT_ENGINE_URL='http://diar-sidecar:8710'",
        "backend: no OT_ENGINE_INTERNAL_SECRET_FILE",
        "backend: the secret is not mounted",
        "celery-worker: no OT_ENGINE_INTERNAL_SECRET_FILE",
    ]


def test_no_compose_file_or_flag_can_bring_the_sidecar_back() -> None:
    assert not list(ROOT.glob("docker-compose.diar*.yml"))
    assert not (ROOT / "docker-compose.engine.yml").exists(), "the engine lives in the base file"
    text = opentr_text()
    for flag in ("--with-engine)", "--no-engine)"):
        assert flag not in text, flag
    assert not re.search(r"--(with|no)-diar", text), "a sidecar flag came back"
