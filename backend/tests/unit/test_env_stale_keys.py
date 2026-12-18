"""Issue #709 (stale .env VALUE detection) in ``opentranscribe.sh``. (The diarization sidecar
status surface of issue #656 went with the sidecar: the engine is in every stack.)

 Fast, hermetic: no Docker, no network, no live stack — a
fake ``docker`` binary is put first on ``PATH`` for the status tests, matching
``test_shipped_scripts_p0_regressions.py``'s convention. Per ``backend/tests/CLAUDE.md``, a
test that executes real infrastructure tooling must be namespace-scoped (issue #693 destroyed
17 live containers this way); these tests never invoke the real ``docker`` binary at all.

- ``check_stale_env_values()`` is a declared table (``STALE_ENV_CHECKS``) consulted by BOTH
  ``preflight_upgrade_env`` and the ``update-full`` new-key report, so a release that
  invalidates a value says so before teardown.
- It must WARN and name the fix, and must NEVER rewrite ``.env``.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MANAGER = REPO_ROOT / "opentranscribe.sh"
COMMON = REPO_ROOT / "scripts" / "lib" / "common.sh"
STALE_LIB = REPO_ROOT / "scripts" / "lib" / "stale-env-values.sh"

pytestmark = pytest.mark.skipif(
    not MANAGER.exists(), reason="opentranscribe.sh not present in this checkout"
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _run_shell(snippet: str, env: dict[str, str] | None = None, cwd: Path | None = None) -> str:
    proc = subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **(env or {})},
        cwd=str(cwd) if cwd else None,
    )
    return _strip_ansi(proc.stdout + proc.stderr).strip()


def _extract_function(script: Path, name: str) -> str:
    fn = subprocess.run(
        ["sed", "-n", f"/^{re.escape(name)}() {{/,/^}}/p", str(script)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert fn.strip(), f"{name}() not found in {script}"
    return fn


def _extract_array(script: Path, name: str) -> str:
    """Extract a `NAME=(\\n...\\n)` bash array declaration."""
    out = subprocess.run(
        ["sed", "-n", f"/^{re.escape(name)}=(/,/^)/p", str(script)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip(), f"{name}=(...) not found in {script}"
    return out


# --------------------------------------------------------------------------- #
# Part 1: stale .env VALUE detection (issue #709)
# --------------------------------------------------------------------------- #


def _check_stale_env_values_snippet(env_contents: str, tmp_path: Path) -> str:
    """Drive the real check_stale_env_values() (plus its table and read_env_value
    dependency) against a synthetic .env, with no other side effects.
    """
    env_file = tmp_path / "dotenv"
    env_file.write_text(env_contents)
    table = _extract_array(STALE_LIB, "STALE_ENV_CHECKS")
    fn = _extract_function(STALE_LIB, "check_stale_env_values")
    snippet = f"""
source {COMMON}
{table}
{fn}
check_stale_env_values {env_file}
"""
    return _run_shell(snippet)


def test_stale_engine_shared_volume_path_is_flagged(tmp_path: Path):
    out = _check_stale_env_values_snippet(
        "ENGINE_SHARED_VOLUME_PATH=/tmp/transcription\n", tmp_path
    )
    assert "ENGINE_SHARED_VOLUME_PATH=/tmp/transcription" in out
    assert "661" in out or "pipeline_scratch" in out


def test_current_engine_shared_volume_path_is_not_flagged(tmp_path: Path):
    """Must-stay-clean: the coded default itself must never be reported as stale."""
    out = _check_stale_env_values_snippet(
        "ENGINE_SHARED_VOLUME_PATH=/scratch/opentranscribe/engine\n", tmp_path
    )
    assert out == ""


def test_gpu_scale_workers_exceeding_max_inflight_is_flagged(tmp_path: Path):
    out = _check_stale_env_values_snippet(
        "GPU_SCALE_WORKERS=4\nOT_ENGINE_MAX_INFLIGHT=2\n", tmp_path
    )
    assert "GPU_SCALE_WORKERS=4" in out
    assert "OT_ENGINE_MAX_INFLIGHT" in out


def test_gpu_scale_workers_within_max_inflight_is_not_flagged(tmp_path: Path):
    out = _check_stale_env_values_snippet(
        "GPU_SCALE_WORKERS=2\nOT_ENGINE_MAX_INFLIGHT=2\n", tmp_path
    )
    assert out == ""


def test_unset_keys_produce_no_findings(tmp_path: Path):
    out = _check_stale_env_values_snippet("SOME_OTHER_KEY=value\n", tmp_path)
    assert out == ""


# --------------------------------------------------------------------------- #
# BACKEND_LITE_IMAGE (issue #895/#896): the OLD .env.example shipped this line SET to
# the exact placeholder `davidamacey/opentranscribe-backend-lite:latest`, which
# overrides deploy/compose/docker-compose.lite.yml's `${BACKEND_LITE_IMAGE:-...${OT_IMAGE_TAG:-latest}}`
# derivation and makes `update --version` / `--rollback` silent no-ops for every lite
# service. Deliberately narrow: flag ONLY that exact value, never any pin whose tag
# merely differs from OT_IMAGE_TAG — a broader rule would also flag a private registry
# mirror, a capability-leg pin, and the release rehearsal's own deliberate local pin,
# none of which are the #895 regression.
# --------------------------------------------------------------------------- #


def test_stale_backend_lite_image_from_the_old_template_is_flagged(tmp_path: Path):
    out = _check_stale_env_values_snippet(
        "BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:latest\n", tmp_path
    )
    assert "BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:latest" in out
    assert "OT_IMAGE_TAG" in out
    assert "895" in out


def test_a_private_registry_backend_lite_image_is_not_flagged(tmp_path: Path):
    """Must-stay-clean: a private-registry mirror is a legitimate, deliberate pin."""
    out = _check_stale_env_values_snippet(
        "BACKEND_LITE_IMAGE=myregistry.internal/opentranscribe-backend-lite:latest\n",
        tmp_path,
    )
    assert out == ""


def test_a_capability_leg_pin_is_not_flagged(tmp_path: Path):
    """Must-stay-clean: a capability-leg pin (e.g. an arm64 host pinning its own arch
    leg) is SUPPOSED to differ from the plain release tag — that is not the regression."""
    out = _check_stale_env_values_snippet(
        "BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:v0.5.0-cpu-arm64\n",
        tmp_path,
    )
    assert out == ""


def test_an_absent_backend_lite_image_is_not_flagged(tmp_path: Path):
    """Must-stay-clean: a commented-out line (the current .env.example shape) must stay
    invisible to this check, same as every other STALE_ENV_CHECKS entry."""
    out = _check_stale_env_values_snippet(
        "#BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:latest\n", tmp_path
    )
    assert out == ""


def test_the_release_rehearsal_local_pin_is_not_flagged(tmp_path: Path):
    """Must-stay-clean, pinning the rejected-broader-rule decision: the release
    rehearsal (scripts/release-tests/test-lite-mode.sh) deliberately pins
    BACKEND_LITE_IMAGE to the version under test, e.g. `:v0.5.0` — a real, deliberate
    pin whose tag differs from `latest` and from OT_IMAGE_TAG's own resolution, and it
    must never be flagged as stale.
    """
    out = _check_stale_env_values_snippet(
        "BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:v0.5.0\n", tmp_path
    )
    assert out == ""


def test_backend_lite_image_stale_check_must_fire_control(tmp_path: Path):
    """Must-fire control, same style as this module's other stale-key checks: a naive
    presence-only check (the shape of the pre-#709 new-key report) says this key is
    fine merely because it exists, even though this exact value is the stale default.
    """
    out = _run_shell(
        "grep -qE '^BACKEND_LITE_IMAGE=' "
        "<(echo 'BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:latest') "
        "&& echo PRESENT || echo ABSENT"
    )
    assert out == "PRESENT", (
        "fixture is wrong: a presence-only check must report this stale value as fine, "
        "which is exactly the gap check_stale_env_values() closes"
    )


def test_check_stale_env_values_never_writes_to_the_env_file(tmp_path: Path):
    """The instructions are explicit: WARN and name the fix, never rewrite .env. A silent
    correction here is exactly how the ENGINE_SHARED_VOLUME_PATH regression hid originally.
    """
    env_file = tmp_path / "dotenv"
    original = (
        "ENGINE_SHARED_VOLUME_PATH=/tmp/transcription\n"
        "GPU_SCALE_WORKERS=4\n"
        "OT_ENGINE_MAX_INFLIGHT=2\n"
        "BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:latest\n"
    )
    env_file.write_text(original)
    table = _extract_array(STALE_LIB, "STALE_ENV_CHECKS")
    fn = _extract_function(STALE_LIB, "check_stale_env_values")
    snippet = f"""
source {COMMON}
{table}
{fn}
check_stale_env_values {env_file} > /dev/null
"""
    _run_shell(snippet)
    assert env_file.read_text() == original, "check_stale_env_values must never modify .env"


def test_adding_a_third_case_is_a_one_line_table_entry_not_a_new_call_site():
    """The whole point of the table: STALE_ENV_CHECKS must be consulted by exactly one
    function (check_stale_env_values, in the sourced lib), which both callers below share —
    not duplicated logic per caller.
    """
    assert STALE_LIB.read_text().count("check_stale_env_values() {") == 1
    assert "check_stale_env_values() {" not in MANAGER.read_text()
    calls = re.findall(r"=\$\(check_stale_env_values \.env\)", MANAGER.read_text())
    assert len(calls) == 2, (
        "expected two call sites (preflight_upgrade_env and the update-full report)"
    )


def test_the_upgrade_reports_run_without_the_stale_value_lib(tmp_path: Path):
    """Must fire: an install whose scripts/lib/stale-env-values.sh is missing (curl-installed
    script alone, or an install predating the file) still upgrades, unwarned, under set -e.
    """
    (tmp_path / ".env").write_text("ENGINE_SHARED_VOLUME_PATH=/tmp/transcription\n")
    snippet = f"""
set -e
YELLOW=''; NC=''
cd {tmp_path}
{_extract_function(MANAGER, "update_report_env_drift")}
update_report_env_drift
echo REPORT_DONE
"""
    out = _run_shell(snippet)
    assert out.endswith("REPORT_DONE"), out
    assert "command not found" not in out, out


def test_preflight_upgrade_env_calls_check_stale_env_values():
    """Hooked into preflight_upgrade_env so a stale value is surfaced BEFORE teardown, same
    placement as issue #670's hard refusal. The report itself lives in
    preflight_print_notices; the preflight must reach it.
    """
    assert "check_stale_env_values" in _extract_function(MANAGER, "preflight_print_notices")
    assert "preflight_print_notices" in _extract_function(MANAGER, "preflight_upgrade_env")


def test_update_full_arm_calls_check_stale_env_values():
    # The stale-value report must run in the update-full command after the new-keys report
    # and before the shared teardown/pull/restart sequence, while the operator can still act.
    report = _extract_function(MANAGER, "update_report_env_drift")
    assert report.index("New settings in this release") < report.index("check_stale_env_values"), (
        "the stale-value check belongs after the new-keys report in update_report_env_drift"
    )
    full = _extract_function(MANAGER, "cmd_update_full")
    assert full.index("update_report_env_drift") < full.index("run_upgrade_sequence"), (
        "check_stale_env_values must run before the teardown sequence, while the operator "
        "can still act"
    )
    sequence = _extract_function(MANAGER, "run_upgrade_sequence")
    assert "compose_down_for_upgrade" in sequence


def test_stale_key_detection_must_fire_control_a_naive_presence_check_would_miss_it():
    """Must-fire control: proves the defect this closes is real — a bare `grep -qE
    '^KEY='` presence check (the shape of the existing new-key report) says the key is fine
    merely because it exists, even though its value is the stale one.
    """
    out = _run_shell(
        "grep -qE '^ENGINE_SHARED_VOLUME_PATH=' <(echo 'ENGINE_SHARED_VOLUME_PATH=/tmp/transcription') "
        "&& echo PRESENT || echo ABSENT"
    )
    assert out == "PRESENT", (
        "fixture is wrong: a presence-only check must report this stale value as fine, "
        "which is exactly the gap check_stale_env_values() closes"
    )
