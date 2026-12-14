"""The release `verify` stage must map the dependency audit's exit codes onto its criterion.

`test_release_criteria_wiring.py` proves `dependency-audit-clean` is declared and recorded. This
runs the real block out of the real `30-verify.sh` against a fake audit interpreter, so a block
that recorded `pass` whatever the audit said (or let `set -e` kill the stage on a clean run)
cannot pass: clean, blocking finding, could-not-run and the recorded opt-out each have their own case.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

VERIFY_SH = Path(__file__).resolve().parents[3] / "scripts" / "release" / "30-verify.sh"
BEGIN = "# Known critical/high advisories in the tree being released."
END = "# ── The criteria file and this script must agree"


def _block() -> str:
    source = VERIFY_SH.read_text(encoding="utf-8")
    assert BEGIN in source and END in source, "the dependency audit block moved or was removed"
    return source[source.index(BEGIN) : source.index(END)]


def _run(tmp_path: Path, audit_exit: int, audit_output: str, env_extra: str = "") -> str:
    fake = tmp_path / "fake-python"
    fake.write_text(f"#!/bin/bash\ncat <<'OUT'\n{audit_output}\nOUT\nexit {audit_exit}\n")
    fake.chmod(0o755)
    script = (
        "set -euo pipefail\n"
        f'CRITERIA_PY="{fake}"\n'
        f"{env_extra}\n"
        'record() { echo "RECORD $1 $2 | ${3:-} | ${5:-}"; }\n'
        f"{_block()}\n"
    )
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_a_clean_audit_records_pass(tmp_path: Path) -> None:
    out = _run(tmp_path, 0, "  npm: 0 finding(s)\ndependency audit clean")
    assert out.startswith("RECORD dependency-audit-clean pass")


def test_a_blocking_advisory_records_fail_and_names_it(tmp_path: Path) -> None:
    out = _run(
        tmp_path, 1, "BLOCKING  npm frontend cross-spawn GHSA-w3gc-668g-rf8f [high]\nFAIL: 1"
    )
    assert out.startswith("RECORD dependency-audit-clean fail")
    assert "GHSA-w3gc-668g-rf8f" in out


def test_an_audit_that_could_not_run_records_not_measured(tmp_path: Path) -> None:
    out = _run(tmp_path, 3, "COULD NOT RUN  pip: pip-audit is not installed")
    assert out.startswith("RECORD dependency-audit-clean not-measured")
    assert "pip-audit is not installed" in out


def test_the_opt_out_is_recorded_as_waived_not_as_a_pass(tmp_path: Path) -> None:
    out = _run(tmp_path, 0, "x", env_extra="export SKIP_DEPENDENCY_AUDIT=true")
    assert out.startswith("RECORD dependency-audit-clean not-measured")
    assert out.endswith("| waived")


@pytest.mark.parametrize("code", [2, 4])
def test_any_other_exit_is_not_a_pass(tmp_path: Path, code: int) -> None:
    assert "pass" not in _run(tmp_path, code, "oops").split("|")[0]
