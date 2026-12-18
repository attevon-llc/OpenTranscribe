"""``run-backend-tests.sh`` says "the harness failed" with ONE exit code, apart from "tests failed".

KR-P006: ``--throwaway-db -n 4`` with about 30 files ended "no tests ran" and the runner passed
pytest's exit 5 on. Under the matrix's ``standard`` leg contract (``scripts/test/test-matrix.sh``) 5 is
NOT MEASURED, which that script counts as a skip and returns 0 for; pytest's 3 (internal error)
reads there as BLOCKED, its 4 (usage error) as an operator abort and its 2 as misuse. So a run
that proved nothing could leave a gate green.

The rule pinned here: the product failed (exit 1) only when the run's JUnit names a failed or
errored test. Any other non-zero pytest status is the harness's: exit 70 and one
``HARNESS FAILED:`` line. The REAL script runs in a copy of the script tree with a stub ``docker``
and a stub interpreter that plays pytest (its status and JUnit come from the environment), so the
control flow is proven without a database. The real-docker runs are recorded in the commit that
added this file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_RUNNER = _REPO / "scripts" / "test" / "run-backend-tests.sh"
EXIT_HARNESS = 70
MANY_FILES = [f"tests/unit/test_m{i:02d}.py" for i in range(24)] + [
    f"tests/api/test_a{i:02d}.py" for i in range(8)
]


def _junit(tests: int, failures: int = 0, errors: int = 0) -> str:
    """A JUnit report with ``tests`` tests, of which some failed or errored."""
    cases = "".join(
        f'<testcase classname="tests.unit.test_m00" name="test_x"><{kind} message="boom"/></testcase>'
        for kind in ["failure"] * failures + ["error"] * errors
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?><testsuites>'
        f'<testsuite name="pytest" tests="{tests}" failures="{failures}" errors="{errors}" '
        f'skipped="0" time="1.0">{cases}</testsuite></testsuites>'
    )


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A copy of the script tree with a stub docker and a stub interpreter (alembic and pytest)."""
    root = tmp_path / "repo"
    (root / "scripts" / "test").mkdir(parents=True)
    (root / "backend").mkdir()
    for rel in MANY_FILES:
        (root / "backend" / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / "backend" / rel).touch()
    shutil.copy(_RUNNER, root / "scripts" / "test" / "run-backend-tests.sh")
    shutil.copytree(_RUNNER.parents[1] / "lib", root / "scripts" / "lib")
    stubs = root / "stubs"
    stubs.mkdir()
    docker = stubs / "docker"
    docker.write_text('#!/bin/bash\n[[ "$1" == version ]] && echo linux/amd64\nexit 0\n')
    docker.chmod(0o755)
    shim = root / "python-shim"
    shim.write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == "-c" ]]; then exit 0; fi\n'
        'if [[ "$*" == *alembic* ]]; then exit 0; fi\n'
        f'printf \'%s\\n\' "$@" > "{root}/pytest-argv.txt"\n'
        'for a in "$@"; do\n'
        '  if [[ "$a" == --junitxml=* && -n "${STUB_JUNIT:-}" ]]; then\n'
        '    printf \'%s\' "$STUB_JUNIT" > "${a#--junitxml=}"\n'
        "  fi\n"
        "done\n"
        'echo "${STUB_TAIL:-stub pytest ran}"\n'
        'exit "${STUB_RC:-0}"\n'
    )
    shim.chmod(0o755)
    return root


def _run(root: Path, *args: str, rc: int, junit: str = "", tail: str = "") -> tuple[int, str]:
    env = {
        **os.environ,
        "PATH": f"{root / 'stubs'}:{os.environ['PATH']}",
        "OT_TEST_OUT_DIR": str(root / "out"),
        "OT_TEST_PYTHON": str(root / "python-shim"),
        "STUB_RC": str(rc),
        "STUB_JUNIT": junit,
        "STUB_TAIL": tail,
    }
    proc = subprocess.run(
        ["bash", str(root / "scripts" / "test" / "run-backend-tests.sh"), *args],
        env=env,
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _harness_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if "HARNESS FAILED:" in line]


def test_no_tests_ran_under_the_throwaway_db_is_a_harness_failure_not_exit_5(
    checkout: Path,
) -> None:
    """KR-P006's shape: ``--throwaway-db <32 files> -n 4`` and pytest ends "no tests ran" (5)."""
    rc, out = _run(
        checkout,
        "--throwaway-db",
        *MANY_FILES,
        "-n",
        "4",
        rc=5,
        junit=_junit(0),
        tail="no tests ran in 0.50s",
    )

    forwarded = (checkout / "pytest-argv.txt").read_text().splitlines()[2:]  # after `-m pytest`
    assert forwarded[: len(MANY_FILES) + 2] == [*MANY_FILES, "-n", "4"], "the selection was altered"
    assert rc == EXIT_HARNESS, (
        f"exit {rc}: 5 is NOT MEASURED (a skip) to scripts/test/test-matrix.sh\n{out}"
    )
    lines = _harness_lines(out)
    assert len(lines) == 1, out
    assert "no tests ran" in lines[0]
    assert f"{len(MANY_FILES)} path" in lines[0], "the line must say how much was asked for"


@pytest.mark.parametrize(
    ("pytest_rc", "meaning"),
    [(2, "interrupted"), (3, "internal error"), (4, "usage error"), (5, "no tests ran")],
)
def test_a_pytest_status_with_no_failed_test_recorded_is_the_harness_code(
    checkout: Path, pytest_rc: int, meaning: str
) -> None:
    rc, out = _run(checkout, "tests/unit/test_m00.py", rc=pytest_rc)

    assert rc == EXIT_HARNESS, out
    lines = _harness_lines(out)
    assert len(lines) == 1, out
    assert meaning in lines[0]


def test_exit_1_with_no_failed_test_in_the_junit_is_the_harness_code(checkout: Path) -> None:
    rc, out = _run(checkout, "tests/unit/test_m00.py", rc=1, junit=_junit(3))

    assert rc == EXIT_HARNESS, out
    assert len(_harness_lines(out)) == 1, out


@pytest.mark.parametrize(
    ("pytest_rc", "junit"),
    [(1, _junit(3, failures=1)), (2, _junit(1, errors=1))],
    ids=["a-failed-test", "a-collection-error"],
)
def test_a_recorded_failed_test_is_the_products_failure(
    checkout: Path, pytest_rc: int, junit: str
) -> None:
    rc, out = _run(checkout, "tests/unit/test_m00.py", rc=pytest_rc, junit=junit)

    assert rc == 1, out
    assert _harness_lines(out) == []
    assert "tests.unit.test_m00::test_x" in out


def test_a_green_run_exits_0_and_names_no_harness_failure(checkout: Path) -> None:
    rc, out = _run(checkout, "--throwaway-db", *MANY_FILES, "-n", "4", rc=0, junit=_junit(40))

    assert rc == 0, out
    assert _harness_lines(out) == []
    assert "PASS  40 passed" in out


def test_exit_0_over_a_junit_with_no_test_is_a_harness_failure(checkout: Path) -> None:
    rc, out = _run(checkout, "tests/unit/test_m00.py", rc=0, junit=_junit(0))

    assert rc == EXIT_HARNESS, out
    assert len(_harness_lines(out)) == 1, out


def test_the_affected_dev_loop_keeps_pytests_own_status(checkout: Path) -> None:
    """``--affected`` is never evidence, and "nothing affected" (5) is a normal answer there."""
    rc, out = _run(checkout, "--affected", "tests/unit/test_m00.py", rc=5)

    assert rc == 5, out
    assert _harness_lines(out) == []


def test_help_documents_the_harness_code(checkout: Path) -> None:
    rc, out = _run(checkout, "--help", rc=0)

    assert rc == 0, out
    assert f"{EXIT_HARNESS} " in out and "HARNESS FAILED" in out
