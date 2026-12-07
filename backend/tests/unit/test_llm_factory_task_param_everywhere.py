"""Every LLM feature names its task when it asks for a service (v0.10.0, plan section 7.1).

Per-task assignment only works if each caller says what it is for. A call that omits ``task=``
silently gets the user's default connection, so a feature added later would ignore the user's
assignment without any test failing. This derives every call of the resolving factories under
``app/`` from the AST and requires the ``task`` keyword. ``task=None`` (the default connection)
is accepted only in the files below, which REPORT on the default rather than serve a feature.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

APP = Path(__file__).resolve().parents[2] / "app"

#: ``LLMService`` factories whose answer depends on the task.
RESOLVING_FACTORIES = frozenset(
    {
        "create_from_settings",
        "create_from_user_settings",
        "describe_for_user",
        "is_configured_for_user",
    }
)
#: Plain functions with the same dependency.
RESOLVING_FUNCTIONS = frozenset({"is_llm_available"})

#: Files that may pass ``task=None``: each reports the user's DEFAULT connection.
DEFAULT_REPORTERS: dict[str, str] = {
    "api/endpoints/llm_status.py": "status and connection test of the user's default connection",
    "api/endpoints/pipeline_settings.py": "the pipeline page describes the default connection",
}


def _resolving_reference(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Attribute)
        and node.attr in RESOLVING_FACTORIES
        and isinstance(node.value, ast.Name)
        and node.value.id == "LLMService"
    ):
        return node.attr
    if isinstance(node, ast.Name) and node.id in RESOLVING_FUNCTIONS:
        return node.id
    return None


def _calls() -> list[tuple[str, int, str, ast.Call]]:
    found = []
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            # The call itself, or the factory handed on as a callable (run_in_threadpool(...)).
            for candidate in (node.func, *node.args):
                name = _resolving_reference(candidate)
                if name is not None:
                    found.append((str(path.relative_to(APP)), node.lineno, name, node))
    return found


def _task_of(call: ast.Call) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == "task"), None)


def test_the_derivation_finds_the_callers_it_is_meant_to_police():
    names = {name for _, _, name, _ in _calls()}
    assert names == RESOLVING_FACTORIES | RESOLVING_FUNCTIONS
    assert len(_calls()) >= 20, "control: the walk must see the feature callers"


def test_every_call_names_its_task():
    missing = [
        f"{rel}:{line} {name}" for rel, line, name, call in _calls() if _task_of(call) is None
    ]
    assert missing == [], "pass task=LLMTask.<TASK> (or task=None in a default reporter)"


def test_only_the_default_reporters_pass_no_task():
    offenders = [
        f"{rel}:{line} {name}"
        for rel, line, name, call in _calls()
        if _passes_none(call) and rel not in DEFAULT_REPORTERS
    ]
    assert offenders == []


def _passes_none(call: ast.Call) -> bool:
    value = _task_of(call)
    return isinstance(value, ast.Constant) and value.value is None


def test_every_default_reporter_still_exists_and_still_needs_the_allowance():
    used = {rel for rel, _, _, call in _calls() if _passes_none(call)}
    assert used == set(DEFAULT_REPORTERS)
