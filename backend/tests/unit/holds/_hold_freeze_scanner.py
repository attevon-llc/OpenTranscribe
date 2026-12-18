"""The AST scanner behind ``test_hold_freeze_coverage.py``: an index of every function of
``app/``, and the classification check of one scanner's tables against it.

Split out of the test module so the tables and the tests stay readable on their own; the
module docstring of ``test_hold_freeze_coverage.py`` describes what the scanner enforces.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[3] / "app"

#: ``hold_guard``'s own answers to "is this file held / frozen".
GUARD_PRIMITIVES = frozenset(
    {
        "hold_state",
        "hold_states",
        "held_pred",
        "not_held_pred",
        "assert_not_held",
        "assert_content_mutable",
        "is_held",
        "is_frozen",
        "frozen_states",
        # A UNION spelling of held_pred for semi-joins (#1337 G8); kept equal to it by
        # tests/api/test_held_file_ids_matches_held_pred.py.
        "held_file_ids",
    }
)

#: Wrappers that count as a guard call. Each must itself call a primitive (pinned below).
GUARD_WRAPPERS: dict[str, str] = {
    "refuse_if_frozen": "api/hold_refusal.py::refuse_if_frozen",
    "refuse_reprocess_if_held": "api/hold_refusal.py::refuse_reprocess_if_held",
    "file_is_frozen": "tasks/holds/hold_skip.py::file_is_frozen",
    "file_is_held": "tasks/holds/hold_skip.py::file_is_held",
    "unheld_file_ids": "services/holds/hold_guard_queries.py::unheld_file_ids",
}

GUARD_CALLS = GUARD_PRIMITIVES | frozenset(GUARD_WRAPPERS)

#: Attribute calls that hand a task to Celery: ``extract_topics_task.delay(...)`` calls the task.
_DISPATCH_ATTRS = frozenset({"delay", "apply_async", "s", "si"})

_WRITE_METHODS = frozenset({"post", "put", "patch", "delete"})

HINT = (
    "classify this write path for legal-hold freeze (see "
    "the legal hold design notes and the tables in "
    "tests/unit/holds/test_hold_freeze_coverage.py)"
)


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


@dataclass
class Index:
    """Every function of a source tree, the names it calls, and its decorators' shape."""

    calls: dict[str, set[str]] = field(default_factory=dict)
    attrs: dict[str, set[str]] = field(default_factory=dict)
    routes: set[str] = field(default_factory=set)
    tasks: set[str] = field(default_factory=set)


def _decorator_kind(dec: ast.expr) -> str | None:
    func = dec.func if isinstance(dec, ast.Call) else dec
    if not isinstance(func, ast.Attribute):
        return None
    base = func.value
    base_name = (
        base.id
        if isinstance(base, ast.Name)
        else base.attr
        if isinstance(base, ast.Attribute)
        else ""
    )
    if base_name.endswith("router") and func.attr in _WRITE_METHODS:
        return "route"
    if func.attr == "task" and isinstance(dec, ast.Call):
        return "task"
    return None


def _called_names(node: ast.AST) -> tuple[set[str], set[str]]:
    names: set[str] = set()
    attrs: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute):
            attrs.add(sub.attr)
        if not isinstance(sub, ast.Call):
            continue
        # A function handed over as an argument is called through (``result_writer=f``).
        for arg in [*sub.args, *(kw.value for kw in sub.keywords)]:
            if isinstance(arg, ast.Name):
                names.add(arg.id)
        func = sub.func
        if isinstance(func, ast.Name):
            names.add(func.id)
        elif isinstance(func, ast.Attribute):
            names.add(func.attr)
            if func.attr in _DISPATCH_ATTRS:
                target = func.value
                if isinstance(target, ast.Name):
                    names.add(target.id)
                elif isinstance(target, ast.Attribute):
                    names.add(target.attr)
    return names, attrs


def build_index(sources: Mapping[str, str]) -> Index:
    """Index ``{relpath: source}``. A function name repeated in one module merges its calls."""
    index = Index()
    for relpath, source in sources.items():
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            key = f"{relpath}::{node.name}"
            names, attrs = _called_names(node)
            index.calls.setdefault(key, set()).update(names)
            index.attrs.setdefault(key, set()).update(attrs)
            for dec in node.decorator_list:
                kind = _decorator_kind(dec)
                if kind == "route" and relpath.startswith("api/endpoints/"):
                    index.routes.add(key)
                elif kind == "task" and relpath.startswith(("tasks/", "services/")):
                    index.tasks.add(key)
    return index


@functools.cache
def app_index() -> Index:
    sources = {
        p.relative_to(APP_ROOT).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(APP_ROOT.rglob("*.py"))
    }
    return build_index(sources)


def fn_name(key: str) -> str:
    return key.rpartition("::")[2]


def chain_problems(index: Index, key: str, chain: tuple[str, ...]) -> list[str]:
    """Why ``key -> chain`` does not reach a guard call; empty when it does."""
    links = list(chain) if chain and chain[0] == key else [key, *chain]
    problems = [f"{key}: {link} does not exist" for link in links if link not in index.calls]
    if problems:
        return problems
    for caller, callee in zip(links, links[1:], strict=False):
        if fn_name(callee) not in index.calls[caller]:
            problems.append(f"{key}: {caller} no longer calls {fn_name(callee)}")
    if not index.calls[links[-1]] & GUARD_CALLS:
        problems.append(f"{key}: {links[-1]} calls no hold guard ({sorted(GUARD_CALLS)})")
    return problems


def _placement_problems(keys: set[str], tables: dict[str, set[str]]) -> list[str]:
    problems: list[str] = []
    for key in sorted(keys):
        homes = [name for name, members in tables.items() if key in members]
        if not homes:
            problems.append(f"{key}: unclassified; {HINT}")
        elif len(homes) > 1:
            problems.append(f"{key}: in more than one table {homes}")
    for name, members in tables.items():
        problems.extend(
            f"{key}: stale {name} entry, no such write path" for key in sorted(members - keys)
        )
    return problems


def _helper_problems(index: Index, key: str, helper: str, reason: str) -> list[str]:
    if not reason.strip():
        return [f"{key}: empty reason"]
    if helper not in index.calls:
        return [f"{key}: guard helper {helper} does not exist"]
    if not index.calls[helper] & GUARD_CALLS:
        return [f"{key}: guard helper {helper} calls no hold guard"]
    return []


def _annotation_problems(index: Index, key: str, chain: tuple[str, ...]) -> list[str]:
    links = list(chain) if chain[0] == key else [key, *chain]
    problems = [
        f"{key}: {caller} no longer calls {fn_name(callee)}"
        for caller, callee in zip(links, links[1:], strict=False)
        if callee not in index.calls or fn_name(callee) not in index.calls.get(caller, set())
    ]
    last = links[-1]
    staged = "stage_content_event" in index.calls.get(last, set())
    if not staged or "CONTENT_HOLD_ANNOTATION" not in index.attrs.get(last, set()):
        problems.append(f"{key}: {last} does not stage content.hold.annotation")
    return problems


def classify(
    keys: set[str],
    index: Index,
    *,
    guarded: Mapping[str, tuple[str, ...]],
    exempt: Mapping[str, str],
    helper_guarded: Mapping[str, tuple[str, str]] | None = None,
    annotated: Mapping[str, tuple[str, ...]] | None = None,
) -> list[str]:
    """Every problem with one scanner's classification; empty means the tree is clean."""
    helper_guarded = helper_guarded or {}
    annotated = annotated or {}
    problems = _placement_problems(
        keys,
        {
            "guarded": set(guarded),
            "exempt": set(exempt),
            "helper_guarded": set(helper_guarded),
            "annotated": set(annotated),
        },
    )
    for key, chain in guarded.items():
        if key in keys:
            problems.extend(chain_problems(index, key, chain))
    for key, (helper, reason) in helper_guarded.items():
        if key in keys:
            problems.extend(_helper_problems(index, key, helper, reason))
    for key, chain in annotated.items():
        if key in keys:
            problems.extend(_annotation_problems(index, key, chain))
    problems.extend(f"{key}: empty reason" for key, reason in exempt.items() if not reason.strip())
    return problems
