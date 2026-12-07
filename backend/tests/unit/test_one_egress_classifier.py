"""Locality has ONE classifier: ``redaction.llm_guard.egress_of`` (plan section 9.5, brief W3).

A second ``egress_of`` over ``(provider, base_url)`` once sat in ``llm_connection_view``. Two
classifiers can disagree, and the answer picks what a model is sent (masked or not) and what it
costs, so the connection list, the task panel and the masking floor must all read the guard's.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
GUARD = "services/redaction/llm_guard.py"


def _definitions_of(name: str) -> list[str]:
    found = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found += [
            str(path.relative_to(APP))
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name
        ]
    return found


def test_the_guard_is_the_only_place_that_defines_egress_of():
    assert _definitions_of("egress_of") == [GUARD]
