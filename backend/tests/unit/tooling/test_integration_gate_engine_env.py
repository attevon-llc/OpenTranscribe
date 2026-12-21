"""The gate hands the stack's engine to the phases that call it, and to no other.

A gate phase runs on the host network and the engine publishes no port, so a phase had neither
``OT_ENGINE_URL`` nor ``OT_ENGINE_INTERNAL_SECRET_FILE`` and ``engine_registered()`` was false:
~170 tests that go through the engine failed "no engine is registered" on a healthy stack.
``scripts/lib/gate-engine-env.sh`` resolves both from the stack's ``ot-engine``
container; the REAL library is run here against a fake ``docker``, and the phase lines and the
container shim are read and run as they are.
"""

from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
GATE = REPO_ROOT / "scripts" / "test" / "run-integration-tests.sh"
LIB = REPO_ROOT / "scripts" / "lib" / "gate-engine-env.sh"
SHIM = REPO_ROOT / "scripts" / "test" / "gate-container-python.sh"

SECRET_PATH = "/stacks/.fresh/demo/engine/ot_engine_internal_secret"
SECRET_DEST = "/run/secrets/ot_engine_internal_secret"


def _fake_docker(tmp_path: Path, *, networks: str, secret_source: str, backend_url: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "docker"
    script.write_text(
        "#!/bin/bash\n"
        'case "$1" in\n'
        "  inspect)\n"
        '    case "$*" in\n'
        f'      *NetworkSettings*) printf "%s" "{networks}" ;;\n'
        f'      *Mounts*) printf "%s" "{secret_source}" ;;\n'
        "    esac ;;\n"
        f'  exec) printf "%s\\n" "{backend_url}" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return bin_dir


def _resolve(
    tmp_path: Path, *, engine: str = "fake-engine", **docker: str
) -> subprocess.CompletedProcess[str]:
    docker.setdefault("networks", "10.200.0.9 ")
    docker.setdefault("secret_source", SECRET_PATH)
    docker.setdefault("backend_url", "http://ot-engine:8710")
    bin_dir = _fake_docker(tmp_path, **docker)
    snippet = f"""
set -uo pipefail
st_container() {{ [ "$1" = ot-engine ] && echo '{engine}' || echo fake-backend; }}
source "{LIB}"
gate_engine_env
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("OT_ENGINE")}
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    return subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, env=env)


def test_the_engines_address_and_secret_path_are_resolved_from_its_container(tmp_path: Path):
    proc = _resolve(tmp_path)

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        "OT_ENGINE_URL=http://10.200.0.9:8710",
        f"OT_ENGINE_INTERNAL_SECRET_FILE={SECRET_PATH}",
    ]
    assert proc.stderr == ""


def test_the_port_is_the_one_the_stacks_own_services_use(tmp_path: Path):
    proc = _resolve(tmp_path, backend_url="http://ot-engine:9911/")

    assert "OT_ENGINE_URL=http://10.200.0.9:9911" in proc.stdout.splitlines()


def test_an_exported_variable_wins_and_is_not_overridden(tmp_path: Path):
    bin_dir = _fake_docker(
        tmp_path, networks="10.200.0.9 ", secret_source=SECRET_PATH, backend_url=""
    )
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    env["OT_ENGINE_URL"] = "http://operator:1"
    env["OT_ENGINE_INTERNAL_SECRET_FILE"] = "/operator/secret"
    snippet = f"""
st_container() {{ echo fake; }}
source "{LIB}"
gate_engine_env
"""
    proc = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, env=env)

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""


def test_no_engine_container_warns_and_resolves_nothing(tmp_path: Path):
    proc = _resolve(tmp_path, engine="")

    assert proc.returncode == 0
    assert proc.stdout == ""
    assert "no running ot-engine container" in proc.stderr


def test_an_engine_with_no_secret_mount_still_gives_the_address_and_warns(tmp_path: Path):
    proc = _resolve(tmp_path, secret_source="")

    assert proc.stdout.splitlines() == ["OT_ENGINE_URL=http://10.200.0.9:8710"]
    assert "secret file" in proc.stderr


def test_the_library_never_reads_the_secret():
    text = LIB.read_text(encoding="utf-8")
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))

    assert not re.search(r"\b(cat|head|tail|base64|xxd)\b[^\n]*secret", code)
    assert "$(<" not in code


def _phase_command(title: str) -> str:
    text = GATE.read_text(encoding="utf-8")
    match = re.search(rf'run_phase(?:_watching_skips)? "{re.escape(title)}"(?:.*\\\n)*.*', text)
    assert match, f"no run_phase invocation for {title!r}"
    return match.group(0)


@pytest.mark.parametrize(
    "title",
    [
        "Integration-marked tests",
        "GPU-marked tests",
        # Its corpus fixture indexes in the test process (eager), so it embeds through the
        # engine itself; without the engine's address it asked http://ot-engine:8710, a name
        # the host network cannot resolve, and every release run failed the harness (D-044).
        "Search quality harness (corpus-dependent)",
    ],
)
def test_the_phases_that_call_the_engine_get_it(title: str):
    assert '"${ENGINE_ENV[@]}"' in _phase_command(title)


@pytest.mark.parametrize("title", ["Unit/API suite", "Security suites (FIPS_MODE=true)"])
def test_the_unit_phases_see_no_engine_even_if_the_shell_exported_one(title: str):
    command = _phase_command(title)
    assert '"${UNIT_ENV[@]}"' in command
    assert "ENGINE_ENV" not in command
    unit_env = re.search(r"^UNIT_ENV=\((.*?)\)$", GATE.read_text(encoding="utf-8"), re.M | re.S)
    assert unit_env
    unset = set(re.findall(r"-u (\w+)", unit_env.group(1)))
    assert {"OT_ENGINE_URL", "OT_ENGINE_INTERNAL_SECRET_FILE"} <= unset


def _shim_argv(tmp_path: Path, secret: Path | None) -> list[str]:
    cache = tmp_path / "models"
    cache.mkdir(exist_ok=True)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "OT_GC_IMAGE": "img:test",
        "OT_GC_ROOT": str(REPO_ROOT),
        "OT_GC_MODEL_CACHE_DIR": str(cache),
    }
    if secret is not None:
        env["OT_ENGINE_INTERNAL_SECRET_FILE"] = str(secret)
        env["OT_ENGINE_URL"] = "http://10.200.0.9:8710"
    proc = subprocess.run(
        [str(SHIM), "--dry-run", "-m", "pytest", "tests/integration", "-q"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 4, proc.stderr
    return shlex.split(proc.stdout.strip())


def test_the_container_mounts_the_secret_read_only_and_forwards_only_its_name(tmp_path: Path):
    secret = tmp_path / "elsewhere" / "ot_engine_internal_secret"
    secret.parent.mkdir()
    secret.write_text("never-in-argv\n", encoding="utf-8")

    words = _shim_argv(tmp_path, secret)

    assert f"type=bind,src={secret},dst={secret},readonly" in words
    forwarded = {words[i + 1] for i, w in enumerate(words) if w == "-e"}
    assert {"OT_ENGINE_URL", "OT_ENGINE_INTERNAL_SECRET_FILE"} <= forwarded
    assert "never-in-argv" not in " ".join(words)


def test_a_phase_without_an_engine_mounts_nothing_for_it(tmp_path: Path):
    words = _shim_argv(tmp_path, None)

    assert not any("ot_engine_internal_secret" in w for w in words)
