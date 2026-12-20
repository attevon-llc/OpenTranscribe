"""Every dispatch of ``summarize_transcript_task`` states its template (plan 10.3).

Four sites used to dispatch it with no ``prompt_uuid`` (retry, the bulk action, reprocess and
stuck-file recovery), so a regenerated summary silently used the owner's current default instead
of the template that made the first one. The enumeration below fails on a fifth site that does
the same, and names exactly which sites exist, so a new one is a decision rather than an accident.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.fixtures.repo_scan import cached_scan

APP = Path(__file__).resolve().parents[3] / "app"

#: Every place ``app/`` dispatches the task, and how it names its template.
EXPECTED_SITES = {
    "api/endpoints/files/bulk_action_handlers.py": 1,
    "api/endpoints/summaries/summarization.py": 1,
    "services/jobs/task_recovery_post_transcription.py": 1,
    "services/transcription/stage_dispatch.py": 1,
    "tasks/summaries/summary_retry.py": 1,
    "tasks/transcription/downstream.py": 1,
}


#: The task's registered name, and the constant ``stage_dispatch`` sends it by.
TASK_NAME = "ai.generate_summary"
TASK_NAME_CONSTANT = "SUMMARIZATION_TASK"


def _sends_by_name(node: ast.Call) -> bool:
    """A ``send_task``-style call (or a wrapper of one) whose first argument names the task."""
    if not node.args:
        return False
    first = node.args[0]
    return (isinstance(first, ast.Constant) and first.value == TASK_NAME) or (
        isinstance(first, ast.Name) and first.id == TASK_NAME_CONSTANT
    )


def _dispatches(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in {"delay", "apply_async"}
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "summarize_transcript_task"
            )
            or _sends_by_name(node)
        )
    ]


def _names_template(call: ast.Call) -> bool:
    """Whether the call passes ``prompt_uuid``: as a keyword, or inside ``kwargs={...}``."""
    for keyword in call.keywords:
        if keyword.arg == "prompt_uuid":
            return True
        if keyword.arg == "kwargs" and isinstance(keyword.value, ast.Dict):
            return any(
                isinstance(key, ast.Constant) and key.value == "prompt_uuid"
                for key in keyword.value.keys
            )
    return False


def _scan(source: str) -> list[bool]:
    return [_names_template(call) for call in _dispatches(ast.parse(source))]


def test_the_scanner_tells_a_named_template_from_a_bare_dispatch():
    assert _scan("summarize_transcript_task.delay(file_uuid=u)") == [False]
    assert _scan("summarize_transcript_task.delay(file_uuid=u, prompt_uuid=p)") == [True]
    assert _scan("summarize_transcript_task.delay(u)") == [False]
    assert _scan("summarize_transcript_task.apply_async(kwargs={'file_uuid': u})") == [False]
    assert _scan("summarize_transcript_task.apply_async(kwargs={'prompt_uuid': p})") == [True]
    assert _scan("other_task.delay(file_uuid=u)") == []
    assert _scan("celery_app.send_task('ai.generate_summary', kwargs={'file_uuid': u})") == [False]
    assert _scan("_send(SUMMARIZATION_TASK, 5, kwargs={'prompt_uuid': p})") == [True]
    assert _scan("celery_app.send_task('ai.extract_topics', kwargs={'file_uuid': u})") == []


def _found_sites() -> dict[str, list[bool]]:
    return cached_scan(f"{__name__}.found_sites", _sweep_sites)


def _sweep_sites() -> dict[str, list[bool]]:
    found: dict[str, list[bool]] = {}
    for path in sorted(APP.rglob("*.py")):
        calls = _scan(path.read_text(encoding="utf-8"))
        if calls:
            found[path.relative_to(APP).as_posix()] = calls
    return found


def test_the_set_of_dispatch_sites_is_the_known_one():
    found = {site: len(calls) for site, calls in _found_sites().items()}

    assert found == EXPECTED_SITES, (
        "summarize_transcript_task is dispatched from a place this test does not know. Give it a "
        "template with summary_template_resolution.template_for_redispatch (or the template the "
        "caller chose) and add it to EXPECTED_SITES."
    )


def test_every_dispatch_site_names_its_template():
    bare = sorted(site for site, calls in _found_sites().items() if not all(calls))

    assert bare == [], f"dispatches that leave the template to the owner's current default: {bare}"
