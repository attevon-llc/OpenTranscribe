"""`test-matrix.sh pre-release` runs exactly the legs no `release.sh` stage runs (R8, R-4).

Dry-run and text only: no leg executes. The union check keeps the selector honest in both
directions, so a new matrix leg is either part of the pre-release run or covered by a release
stage. A claim of coverage is itself checked: the covered leg's command text must be in the stage
script that claims it (B1: the old claim listed 1.1, 1.2 and 1.8, which no stage runs, and a leg 2a
that `test` did not run).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
MATRIX = REPO / "scripts" / "test" / "test-matrix.sh"
RELEASE = REPO / "scripts" / "release" / "release.sh"
TEST_STAGE = REPO / "scripts" / "release" / "60-test.sh"

# Leg -> the `release.sh run` stage that runs that leg's exact command.
RELEASE_COVERED = {"1.6": "verify", "1.9": "verify", "2a": "test", "3": "rehearse", "4": "scan"}

# What may follow a command in a stage script without changing what it checks: end of line, a
# redirection, a pipe, a list operator, the end of a command substitution.
_COMMAND_END = r"(?=[ \t]*(?:$|\d?>|\||&&|;|\)))"


def _dry(*args: str) -> str:
    proc = subprocess.run(
        [str(MATRIX), "--dry-run", *args], cwd=REPO, capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stderr


def _legs() -> dict[str, str]:
    """Leg id -> its command, as bash sees it (the LEGS escapes undone)."""
    block = re.search(r"^LEGS=\(\n(.*?)^\)", MATRIX.read_text(), re.DOTALL | re.MULTILINE)
    assert block
    legs = {}
    for line in block.group(1).splitlines():
        entry = re.match(r'^\s*"(.*)"\s*$', line)
        if entry:
            fields = entry.group(1).split("|")
            legs[fields[0]] = fields[3].replace("\\$", "$").replace('\\"', '"')
    return legs


def _stage_scripts() -> dict[str, str]:
    body = re.search(r"^stage_script\(\) \{\n(.*?)^\}", RELEASE.read_text(), re.DOTALL | re.M)
    assert body, "stage_script() not found in release.sh"
    return dict(re.findall(r'^\s*([a-z]+)\) echo "(\S+)"', body.group(1), re.MULTILINE))


def _code(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    code = "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))
    return code.replace("./scripts/", "scripts/")


def _pre_release_ids() -> list[str]:
    return re.findall(r"^\[dry-run\] (\S+) ", _dry("pre-release"), re.MULTILINE)


def test_pre_release_plus_release_stages_cover_every_leg():
    pre, covered = set(_pre_release_ids()), set(RELEASE_COVERED)
    uncovered = set(_legs()) - pre - covered
    assert not uncovered, f"legs that neither pre-release nor a release stage runs: {uncovered}"


def test_pre_release_repeats_nothing_release_sh_runs():
    assert not set(_pre_release_ids()) & set(RELEASE_COVERED)


@pytest.mark.parametrize(("leg", "stage"), sorted(RELEASE_COVERED.items()))
def test_a_covered_leg_is_run_by_the_stage_that_claims_it(leg: str, stage: str):
    """The B1 check. A leg that IS a stage (`release.sh <stage>` or the stage script) is covered by
    that stage; any other leg's command must appear, word for word, in the stage script."""
    command, script = _legs()[leg], _stage_scripts()[stage]
    is_stage = re.match(r"scripts/release/(?:release\.sh ([a-z]+)|(\d\d-[a-z]+\.sh))\b", command)
    if is_stage:
        ran_stage, ran_script = is_stage.groups()
        assert ran_stage == stage if ran_stage else ran_script == script, (
            f"leg {leg} runs {command!r}, which is not the {stage} stage ({script})"
        )
        return
    text = _code(REPO / "scripts" / "release" / script)
    for part in command.split("&&"):
        part = re.sub(r"^(?:\S*python3?|bash) ", "", part.strip())
        assert re.search(re.escape(part) + _COMMAND_END, text, re.MULTILINE), (
            f"leg {leg} claims `release.sh {stage}` runs {part!r}, but {script} does not"
        )


def test_the_test_stage_runs_what_leg_2a_used_to_run():
    """Leg 2a is `release.sh test`, so 60-test.sh must run leg 2a's gate: --full (as the three
    composable modes), every overlay, the search harness, then the auth e2e on its fresh stack."""
    code = _code(TEST_STAGE)
    args = re.search(r"^GATE_ARGS=\((.*)\)$", code, re.MULTILINE)
    assert args, "60-test.sh no longer names its gate flags in GATE_ARGS"
    modes = {"--backend-only", *args.group(1).split()}
    assert {"--e2e-only", "--frontend-only", "--all-overlays", "--search-quality"} <= modes
    assert re.search(
        r'^scripts/test/run-dev-tests\.sh --backend-only "\$\{GATE_ARGS\[@\]\}" \|\| rc', code, re.M
    )
    assert re.search(
        r'^scripts/test/run-auth-e2e\.sh --fresh "\$FRESH_NAME" --cleanup --skip-pki ', code, re.M
    ), "the test stage must run the auth e2e on its own fresh stack, never the dev stack"
    assert re.search(r"record auth-e2e (pass|fail)", code)


def test_pre_release_runs_the_legs_no_release_stage_runs():
    assert _pre_release_ids() == [
        "1.1e-lint",
        "1.1e-test",
        "1.1e-doc",
        "1.1",
        "1.1b",
        "1.2",
        "1.8",
        "1.10",
        "1.11",
        "2b",
        "2c",
        "2d",
        "3-pki",
    ]


def test_stage_2_and_all_run_leg_2a_last_in_stage_2():
    """CONTROL: the old pre-release-only legs are gone, and 2a (dev stack stopped) follows 2b-2d
    (dev stack up), so `all` stops the stack once, at the stage-2/3 boundary."""
    for arg in ("2", "all"):
        ids = re.findall(r"^\[dry-run\] (\S+) ", _dry(arg), re.MULTILINE)
        assert "2a-overlays" not in ids and "2a-auth" not in ids, arg
        stage2 = [i for i in ids if i.startswith("2")]
        assert stage2 == ["2b", "2c", "2d", "2a"], (arg, stage2)


@pytest.mark.parametrize("leg", ["2a-overlays", "2a-auth"])
def test_a_removed_pre_release_leg_names_where_it_runs_now(leg: str):
    proc = subprocess.run(
        [str(MATRIX), "--dry-run", "--only", leg], cwd=REPO, capture_output=True, text=True
    )
    assert proc.returncode == 2, proc.stderr
    assert f"leg {leg} was removed" in proc.stderr and "release.sh test" in proc.stderr


def test_the_overlay_only_mode_is_gone():
    """Its one caller was leg 2a-overlays. The mode, its marker and its e2e skip ceiling went with
    it; a run that asks for it is a misuse, not a silent full run."""
    proc = subprocess.run(
        [
            str(REPO / "scripts" / "test" / "run-dev-tests.sh"),
            "--overlay-only",
            "--print-overlay-flags",
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "unknown option: --overlay-only" in proc.stderr
    for path in ("pyproject.toml", "backend/pyproject.toml", "backend/tests/e2e/pytest.ini"):
        assert "overlay_gated" not in (REPO / path).read_text(encoding="utf-8"), path
