"""Every rehearsal scenario saves its stack's state and logs before anything tears it down.

Rehearsal run 2 (2026-12-10): the engine served nothing in Scenario A and stopped in Scenario C,
and no engine log existed anywhere to say why. `gr_capture_stack_diagnostics`
(lib/stack-evidence.sh) is registered by `gr_preflight` as an EXIT check, so it runs on a pass and
on a failure, while the stack is still up. These tests run the real function against a fake
`docker`.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

RT = Path(__file__).resolve().parents[3] / "scripts" / "release-tests" / "lib"
EVIDENCE = RT / "stack-evidence.sh"
GUARDRAILS = RT / "guardrails.sh"

FAKE_DOCKER = """#!/bin/bash
echo "$*" >> "{log}"
case "$1" in
  ps) [[ "$*" == *"project=opentranscribe"* ]] || exit 0
      [[ "$*" == *table* ]] && { echo "NAMES IMAGE STATUS"; echo "opentranscribe-ot-engine-1 e Exited (2)"; exit 0; }
      printf 'opentranscribe-ot-engine-1\\nopentranscribe-backend\\n'; exit 0 ;;
  inspect) echo "/$2 state=exited exit=2 restarts=3 oom=false error="; exit 0 ;;
  logs) echo "log of ${@: -1}"; exit 0 ;;
esac
exit 9
"""


def _capture(tmp_path: Path, project: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "docker.log"
    (bindir / "docker").write_text(FAKE_DOCKER.replace("{log}", str(log)), encoding="utf-8")
    (bindir / "docker").chmod(0o755)
    root = tmp_path / "root"
    root.mkdir()
    script = f"""
set -euo pipefail
PATH="{bindir}:$PATH"
gr_log() {{ echo "LOG: $*"; }}
TEST_ROOT="{root}"
GR_SCENARIO_PROJECT="{project}"
source "{EVIDENCE}"
gr_capture_stack_diagnostics
echo "RC=$?"
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    return proc, root / "diagnostics"


@pytest.mark.unit
def test_state_and_every_containers_log_are_saved(tmp_path: Path) -> None:
    proc, diag = _capture(tmp_path, "opentranscribe")

    assert "RC=0" in proc.stdout, proc.stdout + proc.stderr
    assert "opentranscribe-ot-engine-1" in (diag / "ps.txt").read_text(encoding="utf-8")
    assert "state=exited exit=2" in (diag / "state.txt").read_text(encoding="utf-8")
    for name in ("opentranscribe-ot-engine-1", "opentranscribe-backend"):
        assert (diag / f"{name}.log").read_text(encoding="utf-8").strip() == f"log of {name}"
    calls = (tmp_path / "docker.log").read_text(encoding="utf-8")
    assert "ps -a --filter label=com.docker.compose.project=opentranscribe" in calls, (
        "containers in ANY state, of the scenario's own compose project"
    )


@pytest.mark.unit
def test_nothing_is_written_when_the_project_has_no_containers(tmp_path: Path) -> None:
    proc, diag = _capture(tmp_path, "someone-else")

    assert "RC=0" in proc.stdout, proc.stdout + proc.stderr
    assert not diag.exists()


@pytest.mark.unit
def test_preflight_registers_the_capture_on_every_exit() -> None:
    text = GUARDRAILS.read_text(encoding="utf-8")
    preflight = re.search(r"\ngr_preflight\(\) \{.*?\n\}\n", text, re.S)
    assert preflight, "gr_preflight is gone"
    assert "gr_register_exit_check gr_capture_stack_diagnostics" in preflight.group(0)
    cleanup = re.search(r"\ngr_cleanup\(\) \{.*?\n\}\n", text, re.S)
    assert cleanup and 'gr_remove_test_root "$resolved"' in cleanup.group(0)
