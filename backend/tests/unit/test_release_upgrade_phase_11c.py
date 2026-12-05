"""``test-upgrade.sh`` rehearses the v0.8.0 voiceprint upgrade (phase 11c) and records that the
rollback tail offers no speaker-index rollback past it (plan Wave E §7.3 item 5).

Two halves, in the style of ``test_opentr_bench_gates.py``: a static scan of the driver (phase
11c runs after 11b and before the rollback precondition, the not-offered line is recorded inside
the rollback branch before phase 13, the run wait is wrapped in ``timeout``), and the shell
functions executed for real with ``as_record`` captured, so the TO-version gate is proven rather
than grepped.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_RT = Path(__file__).resolve().parents[3] / "scripts" / "release-tests"
_DRIVER = _RT / "test-upgrade.sh"
_LIB = _RT / "lib" / "voiceprint-upgrade.sh"
_VERSIONS = _RT / "lib" / "versions.sh"


def _driver_lines() -> list[str]:
    text = _DRIVER.read_text(encoding="utf-8")
    return text[text.index("# ─── Driver") :].splitlines()


def _index(lines: list[str], pattern: str) -> int:
    hits = [i for i, line in enumerate(lines) if re.search(pattern, line)]
    assert len(hits) == 1, f"{pattern!r} matched {len(hits)} driver lines"
    return hits[0]


def test_phase_11c_runs_after_the_feature_checks_and_before_the_rollback_precondition():
    lines = _driver_lines()
    p11b = _index(lines, r"^phase 11b phase_11b_feature_checks$")
    p11c = _index(lines, r"^phase 11c phase_11c_voiceprint_upgrade$")
    p12 = _index(lines, r"^phase 12 phase_12_assert_rollback_precondition$")
    assert p11b < p11c < p12


def test_the_not_offered_line_is_recorded_in_the_rollback_branch_before_phase_13():
    lines = _driver_lines()
    branch = _index(lines, r'^if \[\[ "\$ROLLBACK_REHEARSAL" == "1" \]\]; then$')
    record = _index(lines, r"^\s+vu_rollback_not_offered$")
    p13 = _index(lines, r"^\s+phase 13 phase_13_stage_rollback_tree$")
    assert branch < record < p13


def test_the_wait_for_the_run_is_bounded_by_timeout():
    body = _LIB.read_text(encoding="utf-8")
    wait = body[body.index("vu_wait_complete() {") : body.index("phase_11c_voiceprint_upgrade() {")]
    assert re.search(r'^\s+timeout "\$VU_WAIT_S" bash -c', wait, re.M), wait
    assert "sleep" in wait and "while :" in wait, "the poll must live inside the timeout"


def _run(script: str, to_version: str) -> str:
    """Source the real libs with ``as_record`` captured; return what was recorded."""
    prelude = (
        "set -euo pipefail\n"
        f'REPO_ROOT="{_RT.parents[1]}"\n'
        f'source "{_VERSIONS}"\n'
        'as_record() { printf "%s|%s|%s\\n" "$1" "$2" "${3:-}"; }\n'
        f'TO_VERSION="{to_version}" ONLY_ROLLBACK=0 TEST_ROOT=/nonexistent\n'
        f'source "{_LIB}"\n'
    )
    done = subprocess.run(
        ["bash", "-c", prelude + script],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout


@pytest.mark.parametrize("to_version", ["0.8.0", "v0.8.1", "0.9.0"])
def test_a_to_version_with_the_upgrade_records_not_offered(to_version):
    out = _run("vu_rollback_not_offered", to_version)
    assert out.startswith("NA|rollback tail: speaker-index restore|not_offered:"), out


@pytest.mark.parametrize("to_version", ["0.7.0", "v0.7.3"])
def test_an_older_to_version_records_nothing_and_skips_11c_as_not_applicable(to_version):
    assert _run("vu_rollback_not_offered", to_version) == ""
    out = _run("phase_11c_voiceprint_upgrade", to_version)
    assert out.startswith("NA|voiceprint upgrade (phase 11c)|"), out
