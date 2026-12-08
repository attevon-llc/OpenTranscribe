"""Tests that need a package the gate image lacks are deselected there, visibly, and nowhere else.

``host_venv_only`` marks the tests that import a model-runtime package the product image no longer
ships (the paper scorer's Whisper normaliser needs ``transformers``). The container gate must
deselect them (a skip would count toward the unit phase's exact skip ceiling), the host venv and
CI must keep running them, and the CUDA device guard must still see an expression that cannot
select a ``gpu`` test.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from tests.conftest import _selection_may_run_gpu_tests

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
GATE = (REPO_ROOT / "scripts" / "run-integration-tests.sh").read_text(encoding="utf-8")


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
    source = (REPO_ROOT / "backend" / "tests" / "unit" / "test_paper_scorer_options.py").read_text()

    for name in (
        "test_whisper_normaliser_equates_spellings_the_repo_normaliser_scores_as_errors",
        "test_whisper_normaliser_cli_defaults_to_the_pinned_spelling_map",
        "test_the_vendored_whisper_spelling_map_is_the_upstream_file_with_its_licence",
    ):
        assert f"@pytest.mark.host_venv_only\ndef {name}(" in source, name


def test_the_speaker_bank_swap_tests_that_run_the_pyannote_fork_carry_the_marker():
    """The fork (pyannote.audio) is a host-venv package; the gate image does not carry it."""
    source = (REPO_ROOT / "backend" / "tests" / "unit" / "test_speaker_bank_swap.py").read_text()

    for name in (
        "test_python_cell_recovers_three_speakers_with_the_forks_clustering",
        "test_ahc_primitives_are_swapped_for_the_run_and_restored_after",
        "test_turns_are_rebuilt_from_hard_clusters",
        "test_the_tool_reports_agreement_between_every_pair_of_cells",
    ):
        assert re.search(rf"@pytest\.mark\.host_venv_only\n(?:@.*\n)*def {name}\(", source), name
