"""The e2e chat phase runs in two lanes, and every chat test is in exactly one (pipeline-review N12).

About 40 chat tests took 509 s serially (wave W0 run 5, ``e2e-chat.xml``), 257 s of it in the three
``test_chat_deleted_source`` tests, which wait for the transcription of a file they upload
themselves. ``run-e2e.sh`` now runs the phase with ``-n 2 --dist loadgroup``: that module is the
``chat-ingest`` group, and every other chat test is the ``chat-turns`` group, which keeps them
serial among themselves (the phase was made serial after three parallel RAG turns pushed one past
the 90 s stream watchdog). ``loadgroup`` sends a group to one worker
(https://pytest-xdist.readthedocs.io/en/stable/distribution.html). An ungrouped chat test would
be scheduled on either worker beside the turns lane, so this scan refuses one.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_E2E = _REPO / "backend" / "tests" / "e2e"
_RUN_E2E = _REPO / "scripts" / "test" / "e2e" / "run-e2e.sh"
_GROUPS = {"chat-ingest", "chat-turns"}


def _marks(decorators: list[ast.expr]) -> list[str]:
    return [ast.unparse(d) for d in decorators]


def _module_marks(tree: ast.Module) -> list[str]:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets
        ):
            value = node.value
            items = value.elts if isinstance(value, ast.List | ast.Tuple) else [value]
            return [ast.unparse(v) for v in items]
    return []


def _group(marks: list[str]) -> set[str]:
    # ast.unparse writes string literals with single quotes.
    return {g for g in _GROUPS if f"pytest.mark.xdist_group('{g}')" in marks}


def _visit(
    body: list[ast.stmt], inherited: list[str], prefix: str, found: dict[str, set[str]]
) -> None:
    for node in body:
        if isinstance(node, ast.ClassDef):
            _visit(
                node.body, inherited + _marks(node.decorator_list), f"{prefix}{node.name}::", found
            )
        elif isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            marks = inherited + _marks(node.decorator_list)
            if "pytest.mark.chat" in marks:
                found[f"{prefix}{node.name}"] = _group(marks)


def chat_tests() -> dict[str, set[str]]:
    """``file::test`` of every chat-marked e2e test -> the xdist groups it carries."""
    found: dict[str, set[str]] = {}
    for path in sorted(_E2E.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        _visit(tree.body, _module_marks(tree), f"{path.name}::", found)
    return found


def test_every_chat_test_is_in_exactly_one_lane() -> None:
    tests = chat_tests()
    assert len(tests) > 30, f"the scan found only {len(tests)} chat tests"
    wrong = {t: sorted(g) for t, g in tests.items() if len(g) != 1}
    assert not wrong, f"chat tests not in exactly one of {sorted(_GROUPS)}: {wrong}"


def test_only_the_self_ingesting_module_is_the_ingest_lane() -> None:
    ingest = {t.split("::")[0] for t, g in chat_tests().items() if g == {"chat-ingest"}}
    assert ingest == {"test_chat_deleted_source.py"}


def test_the_chat_phase_runs_the_two_lanes_side_by_side() -> None:
    source = _RUN_E2E.read_text(encoding="utf-8")
    phase = source[
        source.index('"${ARGS[@]}" -m chat') - 400 : source.index('"${ARGS[@]}" -m chat') + 200
    ]
    assert "-n 2 --dist loadgroup" in phase, "the chat phase no longer runs its two lanes"
