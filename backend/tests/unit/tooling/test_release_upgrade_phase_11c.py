"""``test-upgrade.sh`` rehearses the voiceprint upgrade (phase 11c) and records that the
rollback tail offers no speaker-index rollback past it (plan Wave E §7.3 item 5).

Two halves, in the style of ``test_opentr_bench_gates.py``: a static scan of the driver (phase
11c runs after 11b and before the rollback precondition, the not-offered line is recorded inside
the rollback branch before phase 13, the run wait is wrapped in ``timeout``), and the shell
functions executed for real with ``as_record`` captured, so the gate is proven rather than grepped.
The gate is derived from the two migration chains (``v479`` new in the hop), never a version: a
``>= 0.8.0`` gate recorded N/A for the 0.7.0 release that ships the upgrade (D-050 F4).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_RT = Path(__file__).resolve().parents[4] / "scripts" / "release-tests"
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


def _backend(root: Path, revisions: list[str]) -> Path:
    """A backend tree whose migration chain is ``revisions``, oldest first."""
    versions = root / "backend" / "alembic" / "versions"
    versions.mkdir(parents=True)
    down = None
    for rev in revisions:
        (versions / f"{rev}.py").write_text(
            f'revision = "{rev}"\ndown_revision = {down!r}\n', encoding="utf-8"
        )
        down = rev
    return root / "backend"


_OLD = ["v001_base", "v449_release_060"]
_NEW = [*_OLD, "v479_add_voiceprint_upgrade", "v525_head"]


def _run(tmp_path: Path, script: str, *, to_chain: list[str], from_chain: list[str]) -> str:
    """Source the real libs with ``as_record`` captured; return what was recorded."""
    _backend(tmp_path / "to", to_chain)
    from_backend = _backend(tmp_path / "from", from_chain)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # Every container probe answers nothing, so the run row never reaches `complete`.
    (bindir / "docker").write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    (bindir / "docker").chmod(0o755)
    prelude = (
        "set -euo pipefail\n"
        f'export PATH="{bindir}:$PATH"\n'
        f'REPO_ROOT="{tmp_path / "to"}"\n'
        f'source "{_VERSIONS}"\n'
        'as_record() { printf "%s|%s|%s\\n" "$1" "$2" "${3:-}"; }\n'
        "fc_pg_container() { echo pg; }\n"
        "sc_container() { echo os; }\n"
        'fc_snapshot_speaker_names() { mkdir -p "$(dirname "$1")"; : >"$1"; }\n'
        "VU_WAIT_S=2 VU_POLL_S=1\n"
        f"TO_VERSION=v0.7.0 FROM_VERSION=v0.6.1 ONLY_ROLLBACK=0 TEST_ROOT={tmp_path}\n"
        f'FC_FROM_BACKEND_DIR="{from_backend}"\n'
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


def test_a_hop_that_runs_the_migration_records_not_offered(tmp_path):
    out = _run(tmp_path, "vu_rollback_not_offered", to_chain=_NEW, from_chain=_OLD)
    assert out.startswith("NA|rollback tail: speaker-index restore|not_offered:"), out


def test_the_phase_runs_for_a_hop_that_runs_the_migration_and_can_fail(tmp_path):
    """The 0.7.0 release ships v479: phase 11c must judge it, and with no run row it fails."""
    out = _run(tmp_path, "phase_11c_voiceprint_upgrade", to_chain=_NEW, from_chain=_OLD)
    rows = out.splitlines()
    assert rows[0].startswith("FAIL|VU-1: voiceprint upgrade run completed|"), out
    assert {r.split("|")[0] for r in rows} == {"FAIL"}, out
    assert len(rows) == 4, out


def test_a_from_release_that_already_ran_it_records_nothing_and_skips_11c(tmp_path):
    assert _run(tmp_path, "vu_rollback_not_offered", to_chain=_NEW, from_chain=_NEW) == ""
    out = _run(tmp_path / "b", "phase_11c_voiceprint_upgrade", to_chain=_NEW, from_chain=_NEW)
    assert out.startswith("NA|voiceprint upgrade (phase 11c)|"), out


def test_a_tree_without_the_migration_skips_11c(tmp_path):
    out = _run(tmp_path, "phase_11c_voiceprint_upgrade", to_chain=_OLD, from_chain=_OLD)
    assert out.startswith("NA|voiceprint upgrade (phase 11c)|"), out
