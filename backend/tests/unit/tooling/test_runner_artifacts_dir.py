"""Every test runner can keep its evidence in one durable directory (KR-P002).

The runners wrote junit XML, coverage and logs under /tmp and cleaned or lost them, so a wave's
test ids could not be compared with the next wave's. ``OT_ARTIFACTS_DIR`` / ``--artifacts DIR``
moves all of it under one folder. The runners are driven with a ``docker`` stub that always
fails, so each stops at its stack resolution after the point being tested; no stack is needed.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_SCRIPTS = _REPO / "scripts"
_LIB = _SCRIPTS / "lib" / "artifacts-dir.sh"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    docker = stubs / "docker"
    docker.write_text("#!/bin/bash\nexit 1\n")
    docker.chmod(0o755)
    return {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path / "tmp"),
        "OPENTR_NO_ENV_LINK": "1",
    }


def _run(argv: list[str], env: dict[str, str], cwd: Path = _REPO):
    (Path(env["TMPDIR"])).mkdir(exist_ok=True)
    return subprocess.run(
        argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=120, check=False
    )


def _bash(snippet: str, env: dict[str, str]) -> str:
    result = _run(["bash", "-c", f"source {_LIB}; {snippet}"], env)
    assert result.returncode == 0, result.stderr
    return str(result.stdout).strip()


# ---------------------------------------------------------------- the library


def test_a_component_directory_sits_under_the_root_and_defaults_to_the_legacy_path(env, tmp_path):
    root = tmp_path / "wave"

    assert _bash("artifacts_dir backend legacy-dir", env) == "legacy-dir"
    assert (
        _bash(f"OT_ARTIFACTS_DIR={root} artifacts_dir backend legacy-dir", env) == f"{root}/backend"
    )


def test_set_root_makes_the_directory_absolute_and_exports_it(env, tmp_path):
    out = _bash(
        f"cd {tmp_path}; artifacts_set_root rel/wave; bash -c 'echo $OT_ARTIFACTS_DIR'", env
    )

    assert out == str(tmp_path / "rel" / "wave")
    assert (tmp_path / "rel" / "wave").is_dir()


def test_tee_log_keeps_the_output_and_does_not_double_log_under_a_parent(env, tmp_path):
    root = tmp_path / "wave"
    script = f"OT_ARTIFACTS_DIR={root}; artifacts_tee_log comp; echo hello-from-runner"

    out = _bash(script, env)
    assert "hello-from-runner" in out

    # tee finishes after the shell exits: read the file through a short, bounded retry.
    log = root / "comp" / "run.log"
    for _ in range(50):
        if log.exists() and "hello-from-runner" in log.read_text():
            break
        subprocess.run(["sleep", "0.1"], check=False)
    assert log.read_text().count("hello-from-runner") == 1

    nested = f"OT_ARTIFACTS_DIR={root}; OT_ARTIFACTS_LOGGED=1; artifacts_tee_log other; echo x"
    _bash(nested, env)
    assert not (root / "other").exists(), "a parent that already logs must not be duplicated"


def _slow_tee(tmp_path: Path, env: dict[str, str]) -> dict[str, str]:
    """An env whose ``tee`` pauses first, so a script that does not wait for it loses its tail."""
    slow = tmp_path / "slowbin"
    slow.mkdir()
    tee = slow / "tee"
    tee.write_text('#!/bin/bash\nsleep 1\nexec /usr/bin/tee "$@"\n')
    tee.chmod(0o755)
    return {**env, "PATH": f"{slow}:{env['PATH']}"}


def _run_unpiped(snippet: str, env: dict[str, str]) -> int:
    """Run ``snippet`` with output to /dev/null, so returning means the SHELL exited.

    A captured pipe would also wait for the tee (it holds the pipe's write end) and hide the bug.
    """
    Path(env["TMPDIR"]).mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", "-c", f"source {_LIB}; {snippet}"],
        env=env,
        cwd=_REPO,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=120,
        check=False,
    ).returncode


def test_the_tee_is_waited_for_so_the_last_lines_reach_run_log(env, tmp_path):
    root = tmp_path / "wave"
    script = f"OT_ARTIFACTS_DIR={root}; artifacts_tee_log comp; echo first-line; echo last-line"

    assert _run_unpiped(script, _slow_tee(tmp_path, env)) == 0

    # No retry: the shell has exited, so the file must already be complete.
    assert (root / "comp" / "run.log").read_text() == "first-line\nlast-line\n"


def test_the_sweep_exit_trap_waits_for_the_tee_too(env, tmp_path):
    """test-data-sweep.sh replaces the EXIT trap; its handler must flush the tee, not drop it."""
    root = tmp_path / "wave"
    sweep = _SCRIPTS / "lib" / "test-data-sweep.sh"
    script = (
        f"source {sweep}; TDS_SWEEP_ENABLED=0; OT_ARTIFACTS_DIR={root}; artifacts_tee_log comp; "
        "tds_sweep_at_exit /bin/true /nonexistent; echo last-line; exit 3"
    )

    rc = _run_unpiped(script, _slow_tee(tmp_path, env))

    assert rc == 3, "the run's own exit status must survive the flush"
    assert (root / "comp" / "run.log").read_text() == "last-line\n"


# ---------------------------------------------------------------- the runners


def _wait_for(path: Path, needle: str) -> str:
    for _ in range(50):
        if path.exists() and needle in path.read_text():
            break
        subprocess.run(["sleep", "0.1"], check=False)
    return path.read_text() if path.exists() else ""


def test_run_integration_tests_takes_artifacts_and_logs_into_it(env, tmp_path):
    root = tmp_path / "wave"

    result = _run(
        [str(_SCRIPTS / "test" / "run-integration-tests.sh"), "--artifacts", str(root)], env
    )

    assert result.returncode != 0  # the docker stub: no stack, stopped at resolution
    assert "Unknown option" not in result.stdout
    assert (root / "backend").is_dir()
    assert "OpenTranscribe local test gate" in _wait_for(root / "backend" / "run.log", "gate")


def test_run_e2e_takes_artifacts_and_logs_into_it(env, tmp_path):
    root = tmp_path / "wave"

    result = _run(
        [
            str(_SCRIPTS / "test" / "e2e" / "run-e2e.sh"),
            "--artifacts",
            str(root),
            "--fresh",
            "nostack",
        ],
        env,
    )

    assert result.returncode != 0
    assert "stack-target" in _wait_for(root / "e2e" / "run.log", "stack-target")


def test_run_backend_tests_puts_its_per_checkout_runs_under_the_root(env, tmp_path):
    root = tmp_path / "wave"

    result = _run(
        [str(_SCRIPTS / "test" / "run-backend-tests.sh"), "--log"],
        {**env, "OT_ARTIFACTS_DIR": str(root)},
    )

    del result  # --log of a checkout with no run exits non-zero; only the directory matters here
    runs = list((root / "backend-runs").glob("*/runs"))
    assert len(runs) == 1


def test_an_explicit_per_runner_variable_still_wins(env, tmp_path):
    out = _bash(
        f"OT_ARTIFACTS_DIR={tmp_path}/wave; GATE_ARTIFACT_DIR=/x; "
        'echo "${GATE_ARTIFACT_DIR:-$(artifacts_dir backend legacy-dir)}"',
        env,
    )

    assert out == "/x"


def test_run_dev_tests_help_documents_the_stack_and_artifact_flags(env):
    result = _run([str(_SCRIPTS / "test" / "run-dev-tests.sh"), "--help"], env)

    assert result.returncode == 0
    for flag in ("--fresh NAME", "--project", "--artifacts DIR"):
        assert flag in result.stdout, f"--help does not document {flag}"
    assert not list(Path(env["TMPDIR"]).glob("ot-run-dev-tests.*")), "--help left a report dir"


def test_run_dev_tests_dry_run_reports_where_the_evidence_goes(env, tmp_path):
    root = tmp_path / "wave"

    result = _run(
        [
            str(_SCRIPTS / "test" / "run-dev-tests.sh"),
            "--full",
            "--dry-run",
            "--artifacts",
            str(root),
        ],
        env,
    )

    assert result.returncode == 0, result.stdout[-1500:] + result.stderr[-1500:]
    assert f"evidence directory: {root}/report" in result.stdout
    assert f"backend: {root}/backend" in result.stdout
    assert f"e2e: {root}/e2e" in result.stdout


def test_run_dev_tests_without_a_root_keeps_everything_under_one_report_dir(env):
    result = _run([str(_SCRIPTS / "test" / "run-dev-tests.sh"), "--full", "--dry-run"], env)

    assert result.returncode == 0, result.stdout[-1500:] + result.stderr[-1500:]
    match = re.search(r"evidence directory: (\S+) \(backend: (\S+), e2e: (\S+)\)", result.stdout)
    assert match
    report, backend, e2e = (Path(g) for g in match.groups())
    assert report.parent == Path(env["TMPDIR"])
    assert backend == report / "backend-xml"
    assert e2e == report / "e2e-xml"
    assert os.path.isdir(report)
