"""Tests that need a package the gate image lacks are deselected there, visibly, and nowhere else.

``host_venv_only`` marks the tests that import a model-runtime package the product image no longer
ships (the paper scorer's Whisper normaliser needs ``transformers``). The container gate must
deselect them in its unit, integration and GPU phases (a skip would count toward a phase's
exact skip ceiling; the eval-only metric packages put three into the integration phase's ceiling
of 0), the host venv and CI must keep running them, and the CUDA device guard must still see an
expression that cannot select a ``gpu`` test.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tests.conftest import _selection_may_run_gpu_tests

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
GATE = (REPO_ROOT / "scripts" / "test" / "run-integration-tests.sh").read_text(encoding="utf-8")


def _unit_selection() -> str:
    match = re.search(r'UNIT_SELECTION=\(-m "([^"]+)"\)', GATE)
    assert match, "the container runtime no longer sets the unit phase's marker expression"
    return match.group(1)


def test_the_marker_is_registered_with_its_reason():
    pyproject = tomllib.loads((REPO_ROOT / "backend" / "pyproject.toml").read_text("utf-8"))
    markers = pyproject["tool"]["pytest"]["ini_options"]["markers"]

    assert any(m.startswith("host_venv_only:") for m in markers)


def test_the_unit_phase_deselects_it_only_in_the_container_runtime():
    block = GATE[GATE.index("UNIT_SELECTION=()") :]
    block = block[: block.index("\nfi\n")]

    assert 'if [ "$PYTEST_RUNTIME" = container ]; then' in block
    command = re.search(r'run_phase_watching_skips "Unit/API suite"(?:.*\\\n)*.*', GATE)
    assert command and '"${UNIT_SELECTION[@]}"' in command.group(0)


def test_the_expression_keeps_the_default_deselections_and_the_cuda_guard():
    expression = _unit_selection()

    assert {"not integration", "not gpu", "not host_venv_only"} <= set(expression.split(" and "))
    assert _selection_may_run_gpu_tests(expression) is False


def test_the_paper_normaliser_tests_carry_the_marker():
    source = (
        REPO_ROOT / "backend" / "tests" / "unit" / "tooling" / "test_paper_scorer_options.py"
    ).read_text()

    for name in (
        "test_whisper_normaliser_equates_spellings_the_repo_normaliser_scores_as_errors",
        "test_whisper_normaliser_cli_defaults_to_the_pinned_spelling_map",
        "test_the_vendored_whisper_spelling_map_is_the_upstream_file_with_its_licence",
    ):
        assert f"@pytest.mark.host_venv_only\ndef {name}(" in source, name


def test_the_speaker_bank_swap_tests_that_run_the_pyannote_fork_carry_the_marker():
    """The fork (pyannote.audio) is a host-venv package; the gate image does not carry it."""
    source = (
        REPO_ROOT / "backend" / "tests" / "unit" / "tooling" / "test_speaker_bank_swap.py"
    ).read_text()

    for name in (
        "test_python_cell_recovers_three_speakers_with_the_forks_clustering",
        "test_ahc_primitives_are_swapped_for_the_run_and_restored_after",
        "test_turns_are_rebuilt_from_hard_clusters",
        "test_the_tool_reports_agreement_between_every_pair_of_cells",
    ):
        assert re.search(rf"@pytest\.mark\.host_venv_only\n(?:@.*\n)*def {name}\(", source), name


def _filter_block() -> str:
    block = GATE[GATE.index('HOST_VENV_ONLY_FILTER=""') :]
    return block[: block.index("\nfi\n")]


def test_the_integration_and_gpu_phases_deselect_it_only_in_the_container_runtime():
    """The eval-only scoring test skipped in every container gate until these carried the filter."""
    block = _filter_block()

    assert 'if [ "$PYTEST_RUNTIME" = container ]; then' in block
    assert 'HOST_VENV_ONLY_FILTER=" and not host_venv_only"' in block
    for phase in ("INTEGRATION_SELECTION", "GPU_SELECTION"):
        default = re.search(rf'^{phase}="\$\{{{phase}:-([^}}]+)\}}"$', GATE, re.MULTILINE)
        assert default, f"{phase} no longer has a default expression"
        assert default.group(1).endswith("$HOST_VENV_ONLY_FILTER"), default.group(1)


#: requirements-eval.txt's packages, by import name: a licence boundary, never in the gate image.
_EVAL_ONLY_IMPORTS = ("pytrec_eval", "ir_measures", "rouge_score", "bert_score")


def test_no_test_module_skips_on_an_eval_only_package_at_import():
    """A module-level ``importorskip`` fires at collection, before ``-m`` can deselect it.

    Three modules did exactly that and put three skips into the integration phase, whose
    ceiling is 0, on every container gate (2026-12-09, otfresh-dev).
    """
    offenders = []
    for path in sorted((REPO_ROOT / "backend" / "tests").rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            call = node.value if isinstance(node, (ast.Expr, ast.Assign)) else None
            if not (isinstance(call, ast.Call) and ast.unparse(call.func) == "pytest.importorskip"):
                continue
            module = call.args[0] if call.args else None
            if isinstance(module, ast.Constant) and module.value in _EVAL_ONLY_IMPORTS:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}")

    assert offenders == []


_EVAL_MODULES = (
    "tests/integration/test_rag_eval_harness.py",
    "tests/eval/test_eval_metrics.py",
    "tests/eval/test_eval_answer_text.py",
    "tests/eval/test_eval_search_surface.py",
    "tests/eval/test_eval_report_scored_rows.py",
)


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param(
            "integration and not multi_gpu and not opt_in_gate and not model_matrix and not host_venv_only",
            id="integration",
        ),
        pytest.param(None, id="unit"),
    ],
)
def test_without_the_eval_packages_the_container_selection_collects_no_skip(tmp_path, expression):
    """Collect the eval modules as the gate image would see them: the eval packages absent."""
    blocked = tmp_path / "no-eval-packages"
    blocked.mkdir()
    for name in _EVAL_ONLY_IMPORTS:
        (blocked / f"{name}.py").write_text(
            f'raise ModuleNotFoundError("not in the gate image", name="{name}")\n'
        )
    env = {**os.environ, "PYTHONPATH": str(blocked)}
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "no:testmon",
        "-p",
        "no:cacheprovider",
        *_EVAL_MODULES,
        "-o",
        "addopts=",
        "-m",
        expression or _unit_selection(),
        "--collect-only",
        "-q",
        "-rs",
    ]
    result = subprocess.run(
        command, cwd=REPO_ROOT / "backend", env=env, capture_output=True, text=True, timeout=240
    )

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    assert "SKIPPED" not in result.stdout, result.stdout[-3000:]
    collected = [line for line in result.stdout.splitlines() if "::" in line]
    assert collected, "the selection collected nothing; it proves nothing about the skips"
    assert not any("test_the_chat_retriever_and_the_metric_engine_meet" in c for c in collected)
