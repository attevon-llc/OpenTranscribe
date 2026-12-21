"""The B-doc and B-legacy variants start from the FROM install's own volumes (D-050, F1).

By phase 17b the TO release's OpenSearch has opened ``opensearch_data``, and the FROM release's
OpenSearch cannot open data a newer version wrote. The variants used to restore only the Postgres
dump and start the FROM release on every other volume as the TO release left it, so the FROM
``start`` failed, and its ``gr_die`` inside ``dir="$(uv_reset_to_from ...)"`` ended the whole
hop before its summary. Now phase 06c copies every named volume while the FROM stack is down,
the reset copies them back, and a reset that fails is recorded as FAIL rows and a verdict.
"""

from __future__ import annotations

import pytest

from tests.unit.support._upgrade_variants_shell import VOLUMES
from tests.unit.support._upgrade_variants_shell import docker_calls
from tests.unit.support._upgrade_variants_shell import fake_manager
from tests.unit.support._upgrade_variants_shell import run_variants
from tests.unit.support._upgrade_variants_shell import write_record

pytestmark = pytest.mark.unit

_REFUSED = 'if vs_snapshot opentranscribe "$TEST_ROOT/pre.tsv"; then echo COPIED; else echo "REFUSED $(vs_error)"; fi'


def _copies(tmp_path) -> list[str]:
    return [c for c in docker_calls(tmp_path) if c.startswith("run --rm") and "/from:ro" in c]


def test_the_snapshot_copies_every_named_volume_of_the_project(tmp_path):
    run_variants(
        tmp_path,
        'vs_snapshot opentranscribe "$TEST_ROOT/pre.tsv"',
        GR_SCENARIO_PROJECT="opentranscribe",
        FAKE_VOLUMES=VOLUMES,
    )
    record = (tmp_path / "pre.tsv").read_text(encoding="utf-8").splitlines()
    assert sorted(line.split("\t")[0] for line in record) == sorted(VOLUMES.split())
    copies = _copies(tmp_path)
    for line in record:
        src, snap = line.split("\t")
        assert snap.startswith("ot-reltest-preupgrade-opentranscribe_"), snap
        assert any(f"-v {src}:/from:ro" in c and f"-v {snap}:/to" in c for c in copies), copies


def test_the_snapshot_refuses_while_the_stack_runs(tmp_path):
    done = run_variants(
        tmp_path,
        _REFUSED,
        GR_SCENARIO_PROJECT="opentranscribe",
        FAKE_VOLUMES=VOLUMES,
        FAKE_RUNNING="abc123",
    )
    assert "REFUSED" in done.stdout and "running" in done.stdout, done.stdout
    assert not _copies(tmp_path)


def test_a_stock_volume_without_the_release_test_label_is_never_written(tmp_path):
    done = run_variants(
        tmp_path,
        _REFUSED,
        GR_SCENARIO_PROJECT="opentranscribe",
        FAKE_VOLUMES=VOLUMES,
        FAKE_UNLABELLED="opentranscribe_redis_data",
    )
    assert "REFUSED volume opentranscribe_redis_data carries no" in done.stdout, done.stdout


def test_a_volume_with_the_live_data_marker_is_never_written(tmp_path):
    done = run_variants(
        tmp_path,
        _REFUSED,
        GR_SCENARIO_PROJECT="opentranscribe",
        FAKE_VOLUMES=VOLUMES,
        FAKE_MARKER_RC="0",
    )
    assert "REFUSED" in done.stdout and "live-data marker" in done.stdout, done.stdout
    assert not _copies(tmp_path)


def test_the_restore_puts_back_every_volume_and_empties_newer_ones(tmp_path):
    write_record(tmp_path / "pre.tsv")
    run_variants(
        tmp_path,
        'vs_restore opentranscribe "$TEST_ROOT/pre.tsv"',
        GR_SCENARIO_PROJECT="opentranscribe",
        FAKE_VOLUMES=VOLUMES + " opentranscribe_engine_spool",
    )
    calls = [c for c in docker_calls(tmp_path) if c.startswith("run --rm")]
    for vol in VOLUMES.split():
        want = (f"-v ot-reltest-preupgrade-{vol}:/from:ro", f"-v {vol}:/to")
        assert any(all(w in c for w in want) for c in calls), (vol, calls)
    wipes = [c for c in calls if "-v opentranscribe_engine_spool:/to" in c]
    assert wipes and all("/from" not in c for c in wipes), calls


def test_the_restore_refuses_while_the_stack_runs(tmp_path):
    write_record(tmp_path / "pre.tsv")
    done = run_variants(
        tmp_path,
        'if vs_restore opentranscribe "$TEST_ROOT/pre.tsv"; then echo PUT; else echo "REFUSED $(vs_error)"; fi',
        GR_SCENARIO_PROJECT="opentranscribe",
        FAKE_VOLUMES=VOLUMES,
        FAKE_RUNNING="abc123",
    )
    assert "REFUSED" in done.stdout, done.stdout
    assert not _copies(tmp_path)


def test_the_reset_starts_the_from_release_on_the_restored_volumes(tmp_path):
    write_record(tmp_path / "preupgrade-volumes.tsv")
    manager = fake_manager(tmp_path, "manager-stage")
    fake_manager(tmp_path, "before")
    script = (
        f'_stage_manager_at() {{ printf "%s\\n" "{manager}"; }}\n'
        "sc_container() { echo pg; }\n"
        "uv_reset_to_from doc-unset\n"
        'printf "DIR=%s\\n" "$UV_DIR"\n'
    )
    done = run_variants(
        tmp_path, script, GR_SCENARIO_PROJECT="opentranscribe", FAKE_VOLUMES=VOLUMES
    )
    assert f"DIR={tmp_path}/variant-doc-unset" in done.stdout, done.stdout
    restored = {c.split(" -v ")[2].split(":")[0] for c in _copies(tmp_path)}
    assert restored == set(VOLUMES.split()), restored


@pytest.mark.parametrize(("stop_rc", "start_rc"), [(1, 0), (0, 1)])
def test_a_failed_reset_records_fail_rows_and_the_run_reaches_its_summary(
    tmp_path, stop_rc, start_rc
):
    (tmp_path / "backups").mkdir()
    (tmp_path / "backups" / "pre-upgrade-v0.6.1.sql").write_text("-- dump\n", encoding="utf-8")
    write_record(tmp_path / "preupgrade-volumes.tsv")
    manager = fake_manager(tmp_path, "manager-stage", stop_rc=stop_rc)
    fake_manager(tmp_path, "before", start_rc=start_rc)
    verdicts = tmp_path / "verdicts.tsv"
    script = (
        f'_stage_manager_at() {{ printf "%s\\n" "{manager}"; }}\n'
        "sc_container() { echo pg; }\n"
        f'UPGRADE_VARIANT_VERDICT_FILE="{verdicts}"\n'
        "uv_run_variant doc-unset\n"
        "echo REACHED-SUMMARY\n"
    )
    done = run_variants(
        tmp_path, script, check=False, GR_SCENARIO_PROJECT="opentranscribe", FAKE_VOLUMES=VOLUMES
    )
    assert "REACHED-SUMMARY" in done.stdout, done.stdout + done.stderr
    assert "ROW|FAIL|B-doc (OT_IMAGE_TAG unset): " in done.stdout, done.stdout
    line = verdicts.read_text(encoding="utf-8").strip().split("\t")
    assert line[:3] == ["doc-unset", "v0.6.1", "fail"], line


def test_phase_06c_runs_between_the_backup_and_the_swap():
    from tests.unit.support._upgrade_variants_shell import RELEASE_TESTS

    driver = (RELEASE_TESTS / "test-upgrade.sh").read_text(encoding="utf-8")
    body = driver[driver.index("# ─── Driver") :].splitlines()
    order = [line for line in body if line.startswith(("phase 06b ", "phase 06c ", "phase 07 "))]
    assert order == [
        "phase 06b phase_06b_pre_upgrade_backup",
        "phase 06c uv_phase_snapshot_volumes",
        "phase 07 phase_07_swap_to_new",
    ], order
