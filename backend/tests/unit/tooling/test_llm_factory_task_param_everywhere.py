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

from tests.fixtures.repo_scan import cached_scan

pytestmark = pytest.mark.unit

APP = Path(__file__).resolve().parents[3] / "app"

#: ``LLMService`` factories whose answer depends on the task.
RESOLVING_FACTORIES = frozenset(
    {
        "create_from_settings",
        "create_from_user_settings",
        "describe_for_user",
        "is_configured_for_user",
    }
)
#: Plain functions with the same dependency. ``planned_llm_egress`` decides how a batch task
#: masks the transcript (the remote-LLM floor), so it must ask about the task's connection.
RESOLVING_FUNCTIONS = frozenset({"is_llm_available", "planned_llm_egress"})

#: Files that plan egress (``planned_llm_egress``) or check it (``ensure_prepared_for``), and the
#: one task each serves. Phase 1 masks for the connection of the task it names; phase 2 builds
#: the service for the task it names. If the two differ, text masked for a local default is sent
#: to a remote connection assigned to the task (``ensure_prepared_for`` then refuses forever).
EGRESS_SITES: dict[str, str] = {
    "tasks/summaries/summarization_inputs.py": "SUMMARY",
    "tasks/summaries/summarization.py": "SUMMARY",
    "tasks/speakers/speaker_identification_task.py": "SPEAKER_SUGGESTIONS",
    "tasks/summaries/topic_extraction.py": "TOPICS",
    "services/summaries/topic_extraction_service.py": "TOPICS",
}

#: Files that may pass ``task=None``: each reports the user's DEFAULT connection.
DEFAULT_REPORTERS: dict[str, str] = {
    "api/endpoints/llm/llm_status.py": "status and connection test of the user's default connection",
    "api/endpoints/transcription/pipeline_settings.py": "the pipeline page describes the default connection",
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


def _calls() -> list[tuple[str, int, str, str | None, bool]]:
    """``(file, line, factory, named task or None when absent, task is the literal None)``."""
    return [tuple(row) for row in cached_scan(f"{__name__}.calls", _sweep_calls)]


def _named_task(call: ast.Call) -> str | None:
    task = _task_of(call)
    if task is None:
        return None
    if (
        isinstance(task, ast.Attribute)
        and isinstance(task.value, ast.Name)
        and task.value.id == "LLMTask"
    ):
        return task.attr
    return ast.unparse(task)


def _sweep_calls() -> list[list]:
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
                    found.append(
                        [
                            str(path.relative_to(APP)),
                            node.lineno,
                            name,
                            _named_task(node),
                            _passes_none(node),
                        ]
                    )
    return found


def _task_of(call: ast.Call) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == "task"), None)


def test_the_derivation_finds_the_callers_it_is_meant_to_police():
    names = {name for _, _, name, _, _ in _calls()}
    assert names == RESOLVING_FACTORIES | RESOLVING_FUNCTIONS
    assert len(_calls()) >= 20, "control: the walk must see the feature callers"


def test_every_call_names_its_task():
    missing = [f"{rel}:{line} {name}" for rel, line, name, named, _ in _calls() if named is None]
    assert missing == [], "pass task=LLMTask.<TASK> (or task=None in a default reporter)"


def test_only_the_default_reporters_pass_no_task():
    offenders = [
        f"{rel}:{line} {name}"
        for rel, line, name, _, none in _calls()
        if none and rel not in DEFAULT_REPORTERS
    ]
    assert offenders == []


def _passes_none(call: ast.Call) -> bool:
    value = _task_of(call)
    return isinstance(value, ast.Constant) and value.value is None


def test_every_default_reporter_still_exists_and_still_needs_the_allowance():
    used = {rel for rel, _, _, _, none in _calls() if none}
    assert used == set(DEFAULT_REPORTERS)


def _egress_calls() -> set[str]:
    return set(cached_scan(f"{__name__}.egress_calls", lambda: sorted(_sweep_egress_calls())))


def _sweep_egress_calls() -> set[str]:
    found = set()
    for path in sorted(APP.rglob("*.py")):
        rel = str(path.relative_to(APP))
        if rel.startswith("services/redaction/"):
            continue  # where the two helpers live
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in {"planned_llm_egress", "ensure_prepared_for"}:
                    found.add(rel)
    return found


def test_every_egress_site_is_listed_with_its_task():
    assert _egress_calls() == set(EGRESS_SITES)


def test_each_egress_site_plans_and_sends_for_one_and_the_same_task():
    wrong = []
    for rel, line, name, named, _ in _calls():
        expected = EGRESS_SITES.get(rel)
        if expected is None:
            continue
        if named != expected:
            wrong.append(f"{rel}:{line} {name} task={named} (expected LLMTask.{expected})")
    assert wrong == []
