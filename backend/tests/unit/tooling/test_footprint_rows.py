"""Footprint records, the page generated from them, and the rehearsal's check (plan 05, FP-5).

``scripts/release-tests/lib/footprint-row.sh`` writes one record per footprint; the rehearsal
stage fails a footprint with no record for the commit under test; the page generator refuses a
page or a record that names a footprint ``deploy/footprints.tsv`` lacks. Fixture records stand
in for a release round, which no unit test can run.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
GENERATOR = REPO_ROOT / "scripts" / "build" / "generate-footprints-page.py"
ROW_LIB = REPO_ROOT / "scripts" / "release-tests" / "lib" / "footprint-row.sh"
DATA = REPO_ROOT / "deploy" / "footprints.tsv"
CRITERIA = REPO_ROOT / "scripts" / "release" / "release-criteria.yaml"
HEADER = "footprint\tcontainers\tidle_mem_mb\tclip_seconds\tcommit\n"
COMMIT = "abc1234"


def _records(tmp_path: Path, rows: list[tuple[str, str]]) -> Path:
    path = tmp_path / "footprints.tsv"
    path.write_text(HEADER + "".join(f"{n}\t{c}\t900\t42\t{COMMIT}\n" for n, c in rows))
    return path


def _generate(
    tmp_path: Path, *args: str, records: Path | None = None
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(GENERATOR), "--page", str(tmp_path / "page.md"), *args]
    if records is not None:
        cmd += ["--records", str(records)]
    else:
        cmd += ["--records", str(tmp_path / "none.tsv")]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _outcome(records: Path, name: str, commit: str = COMMIT) -> str:
    script = f'. "{ROW_LIB}"; fpr_outcome "{records}" "{name}" "{commit}"'
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_page_without_records_says_not_measured_and_no_number(tmp_path: Path) -> None:
    assert _generate(tmp_path).returncode == 0
    page = (tmp_path / "page.md").read_text()
    assert page.count("not measured") >= 12  # four cells for each of the three footprints
    assert "GENERATED" in "\n".join(page.splitlines()[:4])
    assert len(page.splitlines()) <= 200
    assert _generate(tmp_path, "--check").returncode == 0


def test_page_with_records_shows_them_and_check_goes_stale_without_regenerating(
    tmp_path: Path,
) -> None:
    _generate(tmp_path)
    records = _records(tmp_path, [("tiny", "9")])
    stale = _generate(tmp_path, "--check", records=records)
    assert stale.returncode == 1
    assert _generate(tmp_path, records=records).returncode == 0
    assert "| 9 | 900 MB | 42 s | `abc1234` |" in (tmp_path / "page.md").read_text()
    assert _generate(tmp_path, "--check", records=records).returncode == 0


def test_page_naming_a_footprint_the_data_file_lacks_fails(tmp_path: Path) -> None:
    _generate(tmp_path)
    page = tmp_path / "page.md"
    page.write_text(page.read_text().replace("| `tiny` |", "| `huge` |", 1))
    result = _generate(tmp_path, "--check")
    assert result.returncode == 1
    assert "'huge'" in result.stderr


def test_record_naming_a_footprint_the_data_file_lacks_fails(tmp_path: Path) -> None:
    result = _generate(tmp_path, records=_records(tmp_path, [("huge", "5")]))
    assert result.returncode == 1
    assert "'huge'" in result.stderr


def test_missing_data_file_is_exit_2(tmp_path: Path) -> None:
    result = _generate(tmp_path, "--data", str(tmp_path / "absent.tsv"))
    assert result.returncode == 2


def test_rehearsal_check_passes_a_recorded_footprint(tmp_path: Path) -> None:
    records = _records(tmp_path, [("tiny", "9"), ("small", "12")])
    assert _outcome(records, "tiny").startswith("pass\t")


def test_rehearsal_check_fails_a_deleted_record(tmp_path: Path) -> None:
    records = _records(tmp_path, [("tiny", "9"), ("small", "12")])
    kept = [line for line in records.read_text().splitlines(True) if not line.startswith("small\t")]
    records.write_text("".join(kept))
    assert _outcome(records, "small").startswith("fail\tno record for footprint small")
    assert _outcome(records, "tiny").startswith("pass\t")


def test_rehearsal_check_fails_another_commit_and_a_zero_container_record(tmp_path: Path) -> None:
    records = _records(tmp_path, [("tiny", "9"), ("small", "0")])
    assert _outcome(records, "tiny", "other").startswith("fail\t")
    assert _outcome(records, "small").startswith("fail\t")
    assert _outcome(tmp_path / "missing.tsv", "tiny").startswith("fail\t")


@pytest.mark.parametrize("name", ["tiny", "small", "standard"])
def test_every_footprint_has_a_declared_and_recorded_criterion(name: str) -> None:
    criterion = f"footprint-{name}"
    assert f"id: {criterion}\n" in CRITERIA.read_text()
    stage = (REPO_ROOT / "scripts" / "release" / "65-rehearse.sh").read_text()
    assert f"record {criterion} " in stage
    assert name in DATA.read_text()
