"""Release-test scripts share one host-neutral, env-overridable runs root.

The default used to be a directory on one developer's machine, hardcoded in every scenario
script and in the cleanup allowlist. It is now defined once in ``lib/test-runs-dir.sh``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_functions

pytestmark = pytest.mark.unit

LIB = REPO_ROOT / "scripts/release-tests/lib/test-runs-dir.sh"
HOST_PATH = "/mnt/nvm/opentranscribe-test-runs"
SCRIPTS = [
    "scripts/release-tests/test-lite-mode.sh",
    "scripts/release-tests/test-cold-model-download.sh",
    "scripts/release-tests/test-upgrade.sh",
    "scripts/release-tests/test-fresh-install.sh",
    "scripts/release-tests/selftest-cleanup.sh",
    "scripts/release-tests/lib/guardrails.sh",
    "scripts/release-tests/lib/model-cache.sh",
    "scripts/release/65-rehearse.sh",
]


def _resolve(env_extra: dict[str, str], var: str = "OT_TEST_RUNS_DIR"):
    env = {"PATH": os.environ["PATH"], "HOME": "/home/u", **env_extra}
    return subprocess.run(
        ["bash", "-c", f'source "{LIB}" && printf %s "${var}"'],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("rel", SCRIPTS)
def test_no_script_hardcodes_the_host_path(rel):
    assert HOST_PATH not in (REPO_ROOT / rel).read_text(encoding="utf-8"), rel


def test_default_is_inside_the_main_checkout(tmp_path):
    main = tmp_path / "main"
    (main / "scripts/release-tests/lib").mkdir(parents=True)
    for name in ("test-runs-dir.sh", "main-checkout.sh"):
        shutil.copy(LIB.with_name(name), main / "scripts/release-tests/lib" / name)
    git = shutil.which("git") or "git"
    subprocess.run([git, "-C", str(main), "init", "-q"], check=True)
    subprocess.run([git, "-C", str(main), "add", "-A"], check=True)
    subprocess.run(
        [
            git,
            "-C",
            str(main),
            "-c",
            "user.email=t@x",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "i",
        ],
        check=True,
    )
    wt = tmp_path / "wt"
    subprocess.run([git, "-C", str(main), "worktree", "add", "-q", str(wt), "-b", "b"], check=True)
    # a worktree resolves to the MAIN checkout, never to itself
    for lib_dir in (main, wt):
        lib = lib_dir / "scripts/release-tests/lib/test-runs-dir.sh"
        out = subprocess.run(
            ["bash", "-c", f'source "{lib}" && printf %s "$OT_TEST_RUNS_DIR"'],
            env={"PATH": os.environ["PATH"], "HOME": "/home/u"},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert out == f"{main.resolve()}/.test-runs"


def test_env_override_and_derived_model_cache():
    assert _resolve({"OT_TEST_RUNS_DIR": HOST_PATH + "/"}).stdout == HOST_PATH
    cache = _resolve({"OT_TEST_RUNS_DIR": HOST_PATH}, "OT_SHARED_MODEL_CACHE")
    assert cache.stdout == HOST_PATH + "/.shared-model-cache"


@pytest.mark.parametrize("bad", ["/", "relative/dir"])
def test_unsafe_root_is_refused(bad):
    result = _resolve({"OT_TEST_RUNS_DIR": bad})
    assert result.returncode != 0
    assert "absolute" in result.stderr


def _protected(runs: Path, probe: str, protected: Path) -> subprocess.CompletedProcess[str]:
    fns = extract_functions(LIB.parent / "guardrails.sh", ["gr_realpath", "gr_path_inside"])
    script = (
        f'GR_PROTECTED_PATHS=("{protected}"); OT_TEST_RUNS_DIR="{runs}"\n{fns}\n'
        f'source {LIB.parent / "protected-paths.sh"}\ngr_inside_protected "{probe}"'
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)


def test_runs_folder_inside_a_protected_checkout_is_the_only_exemption(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    runs = repo / ".test-runs"
    assert _protected(runs, str(runs / "run-1"), repo).returncode == 1  # allowed
    assert _protected(runs, str(repo / "models"), repo).returncode == 0  # still protected
    assert _protected(runs, str(repo), repo).returncode == 0
    # a runs dir equal to the protected path exempts nothing
    assert _protected(repo, str(repo / "x"), repo).returncode == 0
