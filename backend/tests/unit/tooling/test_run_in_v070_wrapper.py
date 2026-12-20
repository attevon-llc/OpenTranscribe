"""The v0.7.0 oracle wrapper builds a locked-down ``docker run`` and never reaches GPU 0.

``--dry-run`` prints the command without Docker, so these tests need neither the image nor a card.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
WRAPPER = REPO_ROOT / "scripts" / "bench" / "run-in-v070.sh"
PIN = (REPO_ROOT / "scripts" / "bench" / "v070-oracle" / "IMAGE").read_text().strip()


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    inherited = {k: v for k, v in os.environ.items() if k not in ("OT_V070_RO", "OT_V070_RW")}
    merged = {**inherited, "MODEL_CACHE_DIR": str(REPO_ROOT / "models"), **(env or {})}
    return subprocess.run(
        [str(WRAPPER), "--dry-run", *args],
        capture_output=True,
        text=True,
        check=False,
        env=merged,
        timeout=60,
    )


def _argv(*args: str, env: dict[str, str] | None = None) -> list[str]:
    result = _run(*args, env=env)
    assert result.returncode == 0, result.stderr
    return shlex.split(result.stdout)


def test_the_image_is_pinned_by_sha256() -> None:
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", PIN)
    argv = _argv("-I", "x.py")
    assert PIN in argv
    assert argv[argv.index(PIN) + 1 :] == ["-P", "x.py"]


def test_the_default_run_is_cpu_only_offline_non_root_and_read_only_on_the_checkout() -> None:
    argv = _argv("x.py")
    assert argv[argv.index("--network") + 1] == "none"
    assert "--gpus" not in argv
    assert "CUDA_VISIBLE_DEVICES=" in argv
    assert argv[argv.index("--user") + 1] == "1000:999"
    assert "HOME=/home/appuser" in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert f"{REPO_ROOT}:{REPO_ROOT}:ro" in argv


def test_gpu_zero_is_refused() -> None:
    result = _run("--gpu", "0", "x.py")
    assert result.returncode == 2
    assert "never GPU 0" in result.stderr
    assert "docker" not in result.stdout


def test_a_forbidden_gpu_from_the_environment_is_refused() -> None:
    assert _run("--gpu", "2", "x.py", env={"OT_FORBIDDEN_GPUS": "0,2"}).returncode == 2


def test_an_allowed_gpu_is_passed_by_index() -> None:
    argv = _argv("--gpu", "1", "x.py")
    assert argv[argv.index("--gpus") + 1] == "device=1"
    assert "CUDA_DEVICE_ORDER=PCI_BUS_ID" in argv
    assert "CUDA_VISIBLE_DEVICES=" not in argv


def test_rw_and_env_mounts_are_read_write_and_everything_else_stays_read_only() -> None:
    argv = _argv("--rw", "/some/out", "--ro", "/some/in", "x.py", env={"OT_V070_RW": "/more/out"})
    mounts = [argv[i + 1] for i, token in enumerate(argv) if token == "-v"]
    assert "/some/in:/some/in:ro" in mounts
    assert [m for m in mounts if m.endswith(":rw")] == [
        "/some/out:/some/out:rw",
        "/more/out:/more/out:rw",
    ]
    assert f"{REPO_ROOT}:{REPO_ROOT}:ro" in mounts


def test_network_is_opt_in_and_python_arguments_are_required() -> None:
    argv = _argv("--net", "x.py")
    assert argv[argv.index("--network") + 1] != "none"
    assert _run().returncode == 2


def test_an_unpinned_image_override_is_refused() -> None:
    result = _run("x.py", env={"OT_V070_IMAGE": "davidamacey/opentranscribe-backend:v0.7.0"})
    assert result.returncode == 2
    assert "pinned by sha256" in result.stderr


def test_the_container_python_keeps_the_user_site_where_the_packages_live() -> None:
    """-I implies -s, and the image's packages are all in appuser's user site."""
    argv = _argv("-I", "-c", "x", "-I")
    python_args = argv[argv.index(PIN) + 1 :]
    assert python_args == ["-P", "-c", "x", "-I"]  # only the leading -I is an interpreter flag
    assert "-s" not in python_args
    assert "PYTHONNOUSERSITE=1" not in argv


def test_the_main_checkouts_git_ignored_data_is_mounted_read_only_from_a_worktree() -> None:
    common = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    main = Path(common).parent
    sources = [Path(a.split(":")[0]) for a in _argv("x.py") if a.endswith(":ro")]
    assert any((main / "benchmark").is_relative_to(source) for source in sources)


ORACLE_DIR = WRAPPER.parent / "v070-oracle"
REQUIREMENTS = ORACLE_DIR / "pytest-requirements.txt"


def _pins() -> list[tuple[str, str, str]]:
    """(name, version, sha256) for each pin of the hash-checked requirements file."""
    pins = []
    for line in REQUIREMENTS.read_text().splitlines():
        match = re.fullmatch(
            r"([A-Za-z0-9_.-]+)==([0-9][^ ]*) --hash=sha256:([0-9a-f]{64})", line.strip()
        )
        if match:
            pins.append((match[1], match[2], match[3]))
    return pins


def test_pytest_requirements_pin_five_packages_each_with_one_sha256() -> None:
    assert not (ORACLE_DIR / "pytest-wheels.sha256").exists()
    pins = _pins()
    assert [name for name, _, _ in pins] == [
        "iniconfig",
        "packaging",
        "pluggy",
        "pygments",
        "pytest",
    ]
    assert len({digest for _, _, digest in pins}) == 5


def test_pytest_comes_from_a_hash_pinned_read_only_wheelhouse_not_a_derived_image(
    tmp_path: Path,
) -> None:
    house = tmp_path / "house"
    house.mkdir()
    wheels = sorted(f"{name}-{version}-py3-none-any.whl" for name, version, _ in _pins())
    for wheel in wheels:
        (house / wheel).write_bytes(b"")
    env = {"OT_V070_WHEELHOUSE": str(house)}
    argv = _argv("--pytest", "-m", "pytest", env=env)
    assert argv[argv.index(PIN) + 1 :] == [
        "-m",
        "pytest",
    ]  # the pinned image itself, no derived tag
    pythonpath = next(a for a in argv if a.startswith("PYTHONPATH=")).split("=", 1)[1].split(":")
    assert [Path(p).name for p in pythonpath] == wheels
    mounts = [argv[i + 1] for i, token in enumerate(argv) if token == "-v"]
    assert f"{house}:{house}:ro" in mounts
    assert not any(a.startswith("PYTHONPATH=") for a in _argv("x.py"))
    assert not (ORACLE_DIR / "Dockerfile").exists()


def test_the_default_wheelhouse_is_a_user_cache_directory_not_the_checkout() -> None:
    env = {"XDG_CACHE_HOME": "/xdg/cache", "OT_V070_WHEELHOUSE": ""}
    argv = _argv("--pytest", "x.py", env=env)
    assert (
        "/xdg/cache/opentranscribe/v070-wheelhouse:/xdg/cache/opentranscribe/v070-wheelhouse:ro"
        in argv
    )


def test_a_wheelhouse_that_does_not_match_the_hashes_is_refused(tmp_path: Path) -> None:
    for name, version, _ in _pins():
        (tmp_path / f"{name}-{version}-py3-none-any.whl").write_bytes(b"not the wheel")
    real = subprocess.run(
        [str(WRAPPER), "--pytest", "-m", "pytest"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "OT_V070_WHEELHOUSE": str(tmp_path)},
        timeout=120,
    )
    assert real.returncode == 3
    assert "does not match its hashes" in real.stderr
