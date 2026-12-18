"""Every surface that lists, downloads, selects or runs a local model applies the profile filter.

An AST scan, not a behaviour test: a new endpoint that takes a model id and forgets the filter
would pass every behavioural test written before it existed. Two checks:

* each known surface calls ``offered_models`` / ``require_offered`` in the named function;
* no API endpoint module reads the local catalog without also importing the profile module.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
FILTER_NAMES = {"offered_models", "require_offered"}

# (module path under app/, function that must call the filter)
SURFACES = [
    ("api/endpoints/local_models/local_models.py", "list_local_models"),
    ("api/endpoints/local_models/local_models.py", "start_local_model_install"),
    ("api/endpoints/local_models/asr_local_model.py", "set_active_local_model"),
    ("api/endpoints/asr/asr_provider_catalog.py", "get_providers"),
    ("api/endpoints/asr/asr_provider_catalog.py", "get_local_models"),
    ("api/endpoints/local_models/asr_local_model.py", "get_active_local_model"),
    ("services/local_models/model_choice.py", "require_offered_local_model"),
    ("services/local_models/model_choice.py", "require_servable_whisper_model"),
    ("tasks/transcription/engine_routing.py", "resolve_engine_route"),
    ("tasks/transcription/engine_task.py", "_job_inputs"),
]


def _function(path: str, name: str) -> ast.AST:
    tree = ast.parse((APP / path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"{path} has no function {name}")


def _called_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Attribute):
                names.add(func.attr)
            elif isinstance(func, ast.Name):
                names.add(func.id)
    return names


@pytest.mark.parametrize(("path", "function"), SURFACES)
def test_the_surface_applies_the_profile_filter(path, function):
    assert _called_names(_function(path, function)) & FILTER_NAMES, f"{path}::{function}"


def test_no_other_endpoint_module_reads_the_catalog_without_the_filter():
    offenders = []
    for module in sorted((APP / "api" / "endpoints").rglob("*.py")):
        text = module.read_text(encoding="utf-8")
        rel = module.relative_to(APP).as_posix()
        if "local_asr_catalog" not in text:
            continue
        if "catalog_profile" not in text:
            offenders.append(rel)
    assert offenders == []


def test_the_engine_job_carries_the_profile_the_api_enforces():
    """The engine holds a job to the same profile the API checked, or a hosted deployment's
    engine would run whatever a stale request names."""
    calls = [
        child
        for child in ast.walk(_function("tasks/transcription/engine_task.py", "_job_inputs"))
        if isinstance(child, ast.Call)
        and isinstance(child.func, ast.Name)
        and child.func.id == "EngineJobInputs"
    ]
    assert len(calls) == 1
    assert "hosted_catalog" in {kw.arg for kw in calls[0].keywords}
