"""Release-test scripts share one host-neutral, env-overridable runs root.

The default used to be a directory on one developer's machine, hardcoded in every scenario
script and in the cleanup allowlist. It is now defined once in ``lib/test-runs-dir.sh``.
"""

from __future__ import annotations

import os
import subprocess

import pytest

from tests.unit._shell_extract import REPO_ROOT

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


def test_default_is_under_xdg_cache():
    assert _resolve({}).stdout == "/home/u/.cache/opentranscribe/test-runs"
    assert _resolve({"XDG_CACHE_HOME": "/x"}).stdout == "/x/opentranscribe/test-runs"


def test_env_override_and_derived_model_cache():
    assert _resolve({"OT_TEST_RUNS_DIR": HOST_PATH + "/"}).stdout == HOST_PATH
    cache = _resolve({"OT_TEST_RUNS_DIR": HOST_PATH}, "OT_SHARED_MODEL_CACHE")
    assert cache.stdout == HOST_PATH + "/.shared-model-cache"


@pytest.mark.parametrize("bad", ["/", "relative/dir"])
def test_unsafe_root_is_refused(bad):
    result = _resolve({"OT_TEST_RUNS_DIR": bad})
    assert result.returncode != 0
    assert "absolute" in result.stderr
