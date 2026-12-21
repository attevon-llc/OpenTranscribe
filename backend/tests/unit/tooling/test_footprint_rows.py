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


def _write_record_under(tmp_path: Path, namespace: str | None) -> list[str]:
    """Run fpr_write_record with a docker stub that lists containers only for one compose project."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    stub = stub_dir / "docker"
    stub.write_text(
        '#!/bin/bash\n[ "$1" = ps ] && case "$*" in\n'
        "*label=com.docker.compose.project=ot-reltest-a-tiny*) echo c1; echo c2;; esac\nexit 0\n"
    )
    stub.chmod(0o755)
    root = tmp_path / "root"
    root.mkdir()
    records = tmp_path / "rec.tsv"
    env = {"PATH": f"{stub_dir}:/usr/bin:/bin"}
    if namespace:
        env["GR_SCENARIO_PROJECT"] = namespace
    script = f'. "{ROW_LIB}"; fpr_write_record "{records}" tiny abc1234 "{root}"'
    subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True, env=env)
    return records.read_text().splitlines()[1].split("\t")


def test_record_counts_the_containers_of_the_scenario_project(tmp_path: Path) -> None:
    row = _write_record_under(tmp_path, "ot-reltest-a-tiny")
    assert int(row[1]) >= 1


def test_fresh_install_does_not_hardcode_the_stock_project_for_its_record() -> None:
    text = (REPO_ROOT / "scripts" / "release-tests" / "test-fresh-install.sh").read_text()
    call = text[text.index("fpr_write_record") :].split("|| true", 1)[0]
    assert "opentranscribe" not in call


def test_publish_installs_the_round_records_where_the_generator_reads_them(tmp_path: Path) -> None:
    records = _records(tmp_path, [("tiny", "9"), ("small", "12"), ("standard", "20")])
    dest = tmp_path / "docs" / "_generated" / "footprints.tsv"
    script = f'. "{ROW_LIB}"; fpr_publish "{records}" "{dest}"'
    subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert dest.read_text() == records.read_text()
    page = tmp_path / "page.md"
    assert _generate(tmp_path, records=dest).returncode == 0
    assert "| 12 | 900 MB | 42 s | `abc1234` |" in page.read_text()


def test_publish_refuses_a_missing_records_file(tmp_path: Path) -> None:
    dest = tmp_path / "out" / "footprints.tsv"
    script = f'. "{ROW_LIB}"; fpr_publish "{tmp_path / "none.tsv"}" "{dest}"'
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert not dest.exists()


def test_rehearsal_publishes_the_records_and_regenerates_the_page() -> None:
    stage = (REPO_ROOT / "scripts" / "release" / "65-rehearse.sh").read_text()
    assert 'fpr_publish_round "$FOOTPRINT_RECORDS" "$REPO_ROOT"' in stage
    assert "generate-footprints-page.py" not in stage, "one publish path: fpr_publish_round"
    assert "generate-footprints-page.py" in ROW_LIB.read_text()


# ── pre-flight R1 (2026-12-21): a green verdict inside a pipeline run must leave the tree clean ──
# The scheduler fails any leg after which `git status --porcelain` changed, so a verdict that wrote
# the docs page turned a green round red.


def _publish_checkout(tmp_path: Path) -> tuple[Path, Path]:
    """A throwaway git checkout laid out as the generator expects, with three passing records."""
    repo = tmp_path / "repo"
    for rel in ("scripts/build/generate-footprints-page.py", "deploy/footprints.tsv"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes((REPO_ROOT / rel).read_bytes())
    page = repo / "docs-site" / "docs" / "operations" / "footprints.md"
    page.parent.mkdir(parents=True)
    page.write_bytes((REPO_ROOT / "docs-site/docs/operations/footprints.md").read_bytes())
    (repo / "backend" / "venv" / "bin").mkdir(parents=True)
    (repo / "backend" / "venv" / "bin" / "python").symlink_to(sys.executable)
    (repo / ".gitignore").write_text(".release/\n")
    records = repo / ".release" / "v9.9.9" / "footprints.tsv"
    records.parent.mkdir(parents=True)
    records.write_text(
        HEADER
        + "".join(
            f"{n}\t{c}\t900\t42\t{COMMIT}\n"
            for n, c in [("tiny", "9"), ("small", "12"), ("standard", "20")]
        )
    )
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        [
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "base",
        ],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return repo, records


def _publish_round(
    repo: Path, records: Path, run_id: str | None
) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(repo.parent)}
    if run_id is not None:
        env["OT_PIPELINE_RUN_ID"] = run_id
    script = f'. "{ROW_LIB}"; fpr_publish_round "{records}" "{repo}"'
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False, env=env, cwd=repo
    )


def _porcelain(repo: Path) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def test_inside_a_pipeline_run_the_verdict_leaves_the_checkout_unchanged(tmp_path: Path) -> None:
    repo, records = _publish_checkout(tmp_path)
    before = _porcelain(repo)

    proc = _publish_round(repo, records, "run-42")

    assert proc.returncode == 0, proc.stderr
    assert _porcelain(repo) == before, "the verdict wrote into the checkout inside a pipeline run"
    assert records.is_file(), "the measured rows stay in the release state"
    command = proc.stdout.strip().splitlines()[-1].strip()
    assert "generate-footprints-page.py" in command, proc.stdout
    # The printed command is the publish: run after the round, it lands the numbers on the page.
    subprocess.run(["bash", "-c", command], cwd=repo, check=True, capture_output=True)
    assert (
        "| 12 | 900 MB | 42 s | `abc1234` |"
        in (repo / "docs-site/docs/operations/footprints.md").read_text()
    )


def test_outside_a_pipeline_run_the_verdict_still_publishes_the_page(tmp_path: Path) -> None:
    repo, records = _publish_checkout(tmp_path)

    proc = _publish_round(repo, records, None)

    assert proc.returncode == 0, proc.stderr
    assert (
        "| 20 | 900 MB | 42 s | `abc1234` |"
        in (repo / "docs-site/docs/operations/footprints.md").read_text()
    )
    assert (repo / "docs-site/docs/operations/_generated/footprints.tsv").read_text() == (
        records.read_text()
    )


# ── fpr_assert_docs: the docs service as deploy/footprints.tsv lays it out (D-053, W5) ──

FOOTPRINT_LIB = REPO_ROOT / "scripts" / "lib" / "footprint.sh"
ASSERTIONS_LIB = REPO_ROOT / "scripts" / "release-tests" / "lib" / "assertions.sh"
DOCS_IMAGE = "davidamacey/opentranscribe-docs:v9.9.9"

#: `docker inspect` answers the docs container's image only when FAKE_DOCS_IMAGE is set. For a
#: missing container the real CLI still writes an empty line to stdout before it fails.
_DOCS_DOCKER = """#!/bin/bash
[ "$1" = inspect ] && [ -n "${FAKE_DOCS_IMAGE:-}" ] && [ "$2" = docs-ctr ] && { echo "$FAKE_DOCS_IMAGE"; exit 0; }
echo
exit 1
"""
_DOCS_CURL = """#!/bin/bash
[ -n "${FAKE_DOCS_CODE:-}" ] || { printf '000'; exit 7; }
printf '%s' "$FAKE_DOCS_CODE"
"""


def _assert_docs(
    tmp_path: Path, footprint: str, *, running: str = "", code: str = ""
) -> tuple[int, int, str]:
    """Run fpr_assert_docs against a stub daemon; return (passes, failures, output)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("docker", _DOCS_DOCKER), ("curl", _DOCS_CURL)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    script = (
        f'. "{FOOTPRINT_LIB}"; . "{ASSERTIONS_LIB}"; . "{ROW_LIB}"; '
        'sc_container() { [ -n "${FAKE_DOCS_IMAGE:-}" ] && echo docs-ctr; return 0; }; '
        f'fpr_assert_docs "{footprint}" "{DOCS_IMAGE}" 6175; echo "counts=$as_pass/$as_fail"'
    )
    proc = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "FAKE_DOCS_IMAGE": running,
            "FAKE_DOCS_CODE": code,
        },
    )
    passes, fails = proc.stdout.rsplit("counts=", 1)[1].strip().split("/")
    return int(passes), int(fails), proc.stdout


def test_footprint_without_docs_passes_only_when_no_docs_container_runs(tmp_path: Path) -> None:
    assert _assert_docs(tmp_path, "tiny")[:2] == (1, 0)
    passes, fails, out = _assert_docs(tmp_path, "tiny", running=DOCS_IMAGE, code="200")
    assert (passes, fails) == (0, 1), out


@pytest.mark.parametrize("name", ["small", "standard"])
def test_footprint_with_docs_still_fails_a_missing_or_broken_docs_service(
    tmp_path: Path, name: str
) -> None:
    assert _assert_docs(tmp_path, name, running=DOCS_IMAGE, code="200")[:2] == (2, 0)
    assert _assert_docs(tmp_path, name)[:2] == (0, 2)
    assert _assert_docs(tmp_path, name, running=DOCS_IMAGE, code="502")[:2] == (1, 1)
    assert _assert_docs(
        tmp_path, name, running="davidamacey/opentranscribe-docs:latest", code="200"
    )[:2] == (1, 1)


def test_docs_check_reads_the_replica_count_from_the_data_file(tmp_path: Path) -> None:
    """The footprint's docs column decides; an unknown footprint is a FAIL, never a skip."""
    docs = {
        line.split("\t")[0]: line.split("\t")[8]
        for line in DATA.read_text().splitlines()
        if line and not line.startswith(("#", "footprint\t"))
    }
    assert docs["tiny"] == "0" and docs["small"] != "0", docs
    assert _assert_docs(tmp_path, "huge")[:2] == (0, 1)


def test_fresh_install_asserts_docs_through_the_footprint_check() -> None:
    body = (REPO_ROOT / "scripts" / "release-tests" / "test-fresh-install.sh").read_text()
    assert 'fpr_assert_docs "${FOOTPRINT_ARG:-standard}"' in body
    assert "sc_container docs" not in body, "a second, footprint-blind docs check came back"
