"""One engine-readiness wait for all three rehearsal scenarios.

The rehearsals used to poll OpenSearch ML Commons for a DEPLOYED model. v0.8.0 registers no ML
Commons model (search embeddings come from the engine), so the thing that must be ready before
a scenario uploads media is the engine itself: `ot-engine healthcheck --ready` exits 0 only when
/readyz is 200 (models verified and loaded), and `ot-engine models status --set <s>` must print
`verified` for every set `ot-engine models list` names.

These tests run the REAL `ac_wait_for_engine_ready` against a fake `docker`.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import script_text

REPO_ROOT = Path(__file__).resolve().parents[4]
RT_DIR = REPO_ROOT / "scripts" / "release-tests"
API_CLIENT = RT_DIR / "lib" / "api-client.sh"
SCENARIOS = ["test-upgrade.sh", "test-fresh-install.sh", "test-lite-mode.sh"]

pytestmark = pytest.mark.skipif(
    not API_CLIENT.exists(), reason="release-test api-client lib not in this checkout"
)

# Behaviour of the fake `docker`, one switch per knob, read from the environment.
FAKE_DOCKER = """#!/bin/bash
echo "$@" >> "$FAKE_DOCKER_LOG"
case "$1" in
  ps)
    [ -n "${FAKE_ENGINE_NAME:-}" ] && echo "$FAKE_ENGINE_NAME"
    exit 0 ;;
  exec)
    shift 2  # exec <container>
    [ "$1" = ot-engine ] || exit 99
    shift
    case "$1" in
      healthcheck) exit "${FAKE_READY_RC:-0}" ;;
      models)
        case "$2" in
          list) printf '%s\\n' ${FAKE_SETS:-diarize embed} ; exit 0 ;;
          status)
            set_name="$4"
            if [ "$set_name" = "${FAKE_UNVERIFIED_SET:-}" ]; then echo "missing"; exit 1; fi
            echo "verified"; exit 0 ;;
        esac ;;
    esac ;;
esac
exit 98
"""


def _run_helper(tmp_path: Path, *, timeout: int = 60, **fake_env: str) -> tuple[int, str, str]:
    """Run ac_wait_for_engine_ready exactly the way the scenarios do: captured, `|| rc=$?`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(FAKE_DOCKER, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)

    snippet = f"""
set -uo pipefail
API_BASE="http://localhost:5174/api"
ENGINE_READY_POLL_S=0
source "{API_CLIENT}"
rc=0
verified=$(ac_wait_for_engine_ready {timeout}) || rc=$?
echo "VERIFIED=$verified"
echo "RC=$rc"
echo "STILL_ALIVE=yes"
"""
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["FAKE_DOCKER_LOG"] = str(tmp_path / "docker.log")
    env.setdefault("FAKE_ENGINE_NAME", "opentranscribe-ot-engine-1")
    env.update(fake_env)
    proc = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, env=env)
    log_file = tmp_path / "docker.log"
    log = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
    return proc.returncode, proc.stdout, log


@pytest.mark.unit
def test_the_budget_is_derived_from_named_parts_not_a_bare_constant() -> None:
    text = API_CLIENT.read_text(encoding="utf-8")

    assert "ENGINE_READY_TIMEOUT_S" in text
    assert re.search(r"ENGINE_READY_TIMEOUT_S=.*ENGINE_SERVING_BUDGET_S", text), (
        "the readiness budget must be built from its named parts, with the derivation commented"
    )
    assert "ML_DEPLOY_TIMEOUT_S" not in text and "_plugins/_ml" not in text, (
        "the OpenSearch ML Commons wait is gone: the app registers no ML model any more"
    )


@pytest.mark.unit
@pytest.mark.parametrize("name", SCENARIOS)
def test_every_scenario_uses_the_shared_helper(name: str) -> None:
    path = RT_DIR / name
    if not path.exists():
        pytest.skip(f"{name} not present in this checkout")
    text = script_text(path)

    assert "ac_wait_for_engine_ready" in text, (
        f"{name} must wait on engine readiness through the shared helper, not its own loop"
    )
    assert "ac_wait_for_ml_model_deployed" not in text, f"{name} still waits on ML Commons"
    guarded = [
        line for line in text.splitlines() if "ac_wait_for_engine_ready" in line and "$(" in line
    ]
    assert guarded and all("||" in line for line in guarded), (
        f"{name} must guard the captured call — api-client.sh sources with `set -e`, so a "
        f"bare non-zero return truncates every phase after it: {guarded}"
    )


@pytest.mark.unit
def test_helper_reports_the_verified_set_count_and_succeeds(tmp_path: Path) -> None:
    rc, out, log = _run_helper(tmp_path)

    assert "RC=0" in out, out
    assert "VERIFIED=2" in out, f"the count must be echoed for the caller's as_assert_ge: {out!r}"
    assert "label=com.docker.compose.service=ot-engine" in log, (
        f"the engine container is found by compose service label: {log!r}"
    )
    assert "label=com.docker.compose.project=" in log, f"and scoped to the project: {log!r}"
    assert "exec opentranscribe-ot-engine-1 ot-engine healthcheck --ready" in log
    assert "models status --set diarize" in log and "models status --set embed" in log


@pytest.mark.unit
def test_not_ready_times_out_with_zero_without_dying(tmp_path: Path) -> None:
    """A timeout is a finding to RECORD, not a reason to truncate later phases (#617/#618)."""
    rc, out, _ = _run_helper(tmp_path, timeout=0, FAKE_READY_RC="1")

    assert "RC=1" in out, out
    assert "VERIFIED=0" in out, out
    assert "STILL_ALIVE=yes" in out and rc == 0, out


@pytest.mark.unit
def test_ready_but_an_unverified_set_fails_with_zero(tmp_path: Path) -> None:
    """/readyz 200 is not enough: every listed set must also report `verified`."""
    rc, out, _ = _run_helper(tmp_path, FAKE_UNVERIFIED_SET="embed")

    assert "RC=1" in out, out
    assert "VERIFIED=0" in out, out
    assert "STILL_ALIVE=yes" in out and rc == 0, out


@pytest.mark.unit
def test_no_engine_container_fails_with_zero(tmp_path: Path) -> None:
    rc, out, log = _run_helper(tmp_path, timeout=0, FAKE_ENGINE_NAME="")

    assert "RC=1" in out and "VERIFIED=0" in out, out
    assert "exec" not in log, f"nothing to exec into: {log!r}"


@pytest.mark.unit
def test_engine_is_looked_up_in_the_scenario_project_not_the_label_namespace(
    tmp_path: Path,
) -> None:
    """Rehearsal run 2: A's stack ran as project `opentranscribe` (the installer's), but the
    lookup filtered on TEST_PROJECT_NAME=`ot-reltest-fresh`, a cleanup label namespace, and
    reported "container: none" for a running engine."""
    _, out, log = _run_helper(
        tmp_path,
        TEST_PROJECT_NAME="ot-reltest-fresh",
        GR_SCENARIO_PROJECT="opentranscribe",
        COMPOSE_PROJECT_NAME="",
    )

    assert "label=com.docker.compose.project=opentranscribe " in log + " ", log
    assert "ot-reltest-fresh" not in log, f"the label namespace is not a compose project: {log!r}"
    assert "RC=0" in out, out
