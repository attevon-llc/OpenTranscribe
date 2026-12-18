"""A module measured after another one in the same mutants/ cache is still ONE run.

mutmut 3.8.1's progress counter sums every source file in ``backend/mutants/``, so the
counter-versus-summary cross-check in ``run-mutation-tests.sh`` called a complete run of
``external_token`` (counter 562/2 = dependencies' 373/1 + its own 189/1) and of
``lifecycle_gates`` (1018/10) "not one run", and the gate's mutation ratchet reported both NOT
MEASURED (2026-12-09). ``lib/mutation_counter_scope.py`` reads the other modules' share through
mutmut's own loader and summary function; ``finalize_run_evidence`` takes it out.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_LIB = _ROOT / "scripts" / "lib"
_SCRIPT = _ROOT / "scripts" / "test" / "run-mutation-tests.sh"
_PYPROJECT = _ROOT / "backend" / "pyproject.toml"

_OWN = "app/api/endpoints/auth/external_token.py"
_OWN_DOTTED = "app.api.endpoints.auth.external_token"
_OTHER = "app/api/endpoints/auth/dependencies.py"
_UNRUN = "app/api/endpoints/auth/lifecycle_gates.py"


def _write_meta(root: Path, path: str, exit_codes: Sequence[int | None]) -> None:
    """A ``mutants/<path>.meta`` in the shape mutmut 3.8.1's ``SourceFileMutationData`` saves."""
    stem = path.removesuffix(".py").replace("/", ".")
    meta = root / "mutants" / f"{path}.meta"
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(
        json.dumps(
            {
                "exit_code_by_key": {
                    f"{stem}.x_f__mutmut_{i}": code for i, code in enumerate(exit_codes, 1)
                },
                "durations_by_key": {},
                "estimated_durations_by_key": {},
            }
        )
    )


def _cache(root: Path) -> None:
    """dependencies measured (373 checked, 1 survived), lifecycle_gates generated but never run."""
    _write_meta(root, _OTHER, [0] + [1] * 372)
    _write_meta(root, _UNRUN, [None] * 456)
    _write_meta(root, _OWN, [1, 0])


def _scope():
    sys.modules.pop("mutation_counter_scope", None)
    sys.path.insert(0, str(_LIB))
    try:
        return importlib.import_module("mutation_counter_scope")
    finally:
        sys.path.remove(str(_LIB))


@pytest.mark.host_venv_only
def test_the_tally_is_what_mutmut_itself_counts_for_the_other_files(tmp_path):
    from mutmut.mutation.data import SourceFileMutationData
    from mutmut.stats import collect_stat

    codes = [None, 0, 1, 3, 5, 33, 34, 36, -11, 2, 37, 0]
    _write_meta(tmp_path, _OTHER, codes)
    _write_meta(tmp_path, _OWN, [0, 0, 0])
    scope = _scope()

    checked, survived = scope.other_files_tally(tmp_path, [_OWN, _OTHER, _UNRUN], _OWN)

    data = SourceFileMutationData(path=_OTHER)
    data.exit_code_by_key = {f"m{i}": code for i, code in enumerate(codes)}
    mutmut_says = collect_stat(data)
    assert (checked, survived) == (11, 2)
    assert (checked, survived) == (
        mutmut_says.total - mutmut_says.not_checked,
        mutmut_says.survived,
    )


@pytest.mark.host_venv_only
def test_the_cli_reads_the_files_mutmut_loads_from_pyproject(tmp_path):
    _cache(tmp_path)

    result = subprocess.run(
        [
            sys.executable,
            str(_LIB / "mutation_counter_scope.py"),
            "--mutants-root",
            str(tmp_path),
            "--pyproject",
            str(_PYPROJECT),
            "--module-path",
            _OWN,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["373", "1"]


def _run_log(path: Path) -> None:
    """What `mutmut run` tees for external_token after dependencies, in one cache: the counter
    carries dependencies' 373/1 beside this run's 2 mutants (1 killed, 1 survived)."""
    progress = "\r".join(
        f"⠋ {n}/831  🎉 {n - 1} 🫥 0  ⏰ 0  🤔 0  🙁 1  🔇 0  🧙 0" for n in (373, 374)
    )
    path.write_text(
        f"{progress}\r⠋ 375/831  🎉 373 🫥 0  ⏰ 0  🤔 0  🙁 2  🔇 0  🧙 0\n"
        "\nMutant results\n--------------\n"
        f"🎉 {_OWN_DOTTED}.x_f__mutmut_1\n🙁 {_OWN_DOTTED}.x_f__mutmut_2\n"
    )


@pytest.mark.host_venv_only
def test_a_module_measured_after_another_in_the_same_cache_is_admissible(tmp_path):
    _cache(tmp_path / "root")
    out = tmp_path / "out"
    out.mkdir()
    _run_log(out / "external_token.log")
    # The fixture run has 1 survivor of 2; the ratchet row is the fixture's own, not the repo's
    # (whose external_token floor falls as tests kill survivors).
    baselines = tmp_path / "repo" / "scripts" / "test" / "mutation-baselines.tsv"
    baselines.parent.mkdir(parents=True)
    baselines.write_text("external_token\t1\t93\t2026-12-10\tfixture row\n")
    script = f"""
        export OT_MUTATION_OUT_DIR={out}
        source {_SCRIPT}
        REPO_ROOT={tmp_path / "repo"}
        report_survivor_locations() {{ :; }}
        MUTANTS_ROOT={tmp_path / "root"}
        VENV_BIN={Path(sys.executable).parent}
        finalize_run_evidence external_token {out / "external_token.log"} 100 0 0
        check_baseline external_token
    """
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=120, cwd=tmp_path
    )

    marker = next(
        ln
        for ln in (out / "external_token.log").read_text().splitlines()
        if ln.startswith("=== OT-MUTATION-SUMMARY END")
    )
    assert "mutants=2 survived=1 " in marker
    assert "run_mutants=2 run_survived=1 other_files_mutants=373 other_files_survived=1" in marker
    assert result.returncode == 0, result.stdout + result.stderr
    assert "holding at 1" in result.stdout


def test_an_unreadable_cache_leaves_the_raw_counter_and_the_run_is_refused(tmp_path):
    """Fail closed: without the other modules' share the counter cannot be scoped."""
    out = tmp_path / "out"
    out.mkdir()
    _run_log(out / "external_token.log")
    (tmp_path / "root" / "mutants").mkdir(parents=True)
    (tmp_path / "root" / "mutants" / f"{_OTHER}.meta").parent.mkdir(parents=True)
    (tmp_path / "root" / "mutants" / f"{_OTHER}.meta").write_text("{not json")
    script = f"""
        export OT_MUTATION_OUT_DIR={out}
        source {_SCRIPT}
        report_survivor_locations() {{ :; }}
        MUTANTS_ROOT={tmp_path / "root"}
        VENV_BIN={Path(sys.executable).parent}
        finalize_run_evidence external_token {out / "external_token.log"} 100 0 0
        check_baseline external_token
    """
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=120, cwd=tmp_path
    )

    assert result.returncode == 4, result.stdout + result.stderr
    assert "tally disagrees" in result.stderr
