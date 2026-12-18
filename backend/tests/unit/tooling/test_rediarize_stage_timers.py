"""The re-diarize task times its diarization and speaker-assignment steps (issue #1171).

#1171 listed them as missing ("only speaker embedding emits timing there today"); the pipeline
plan work added them. Pinned structurally, because a task body cannot run without a stack: each
step's call sits inside a ``stage_timing.stage(<name>, ...)`` block, so a refactor that moves
the call out of the block turns the stage's records and metrics silently empty.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SOURCE = (
    Path(__file__).resolve().parents[3] / "app" / "tasks" / "diarization" / "rediarize_task.py"
)


def _stage_name(item: ast.withitem) -> str | None:
    call = item.context_expr
    if (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "stage"
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "stage_timing"
        and call.args
        and isinstance(call.args[0], ast.Constant)
    ):
        return str(call.args[0].value)
    return None


def _calls_inside(stage: str) -> set[str]:
    """Names of functions called inside every ``with stage_timing.stage(<stage>, ...)`` block."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(_SOURCE.read_text())):
        if isinstance(node, ast.With) and any(_stage_name(i) == stage for i in node.items):
            names |= {
                n.func.id
                for child in node.body
                for n in ast.walk(child)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            }
    return names


@pytest.mark.parametrize(
    ("stage", "call"),
    [("diarization", "_detect"), ("speaker_assignment", "_merge_turns"), ("finalize", "_save")],
)
def test_rediarize_emits_diarization_and_assignment_timings(stage, call):
    assert call in _calls_inside(stage), f"{call}() must run inside stage_timing.stage({stage!r})"
