"""FROZEN reference implementation of the orphan detector (the quadratic one, as of 2026-12-20).

It is the oracle ``test_audit_tests_orphans_scaling.py`` compares the fast implementation against.
Do not optimise or edit it. Original docstring follows.

Orphan fixtures and helper modules: code under the test tree that nothing uses.

This is a tree-wide check (an orphan is an absence across files), so it runs once over every
file's source instead of per function. A fixture is requested by a parameter name, by a string
(``usefixtures``, ``getfixturevalue``, ``indirect=``), by an import of its function, or it is
autouse. Visibility follows pytest: a ``conftest.py`` fixture is seen below its own folder, any
other fixture only in its own module (or where it is imported). The name test is deliberately
loose (any parameter or string of that name in scope counts), so it errs toward "used".
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import PurePosixPath

from audit_tests.common import is_fixture
from audit_tests.findings import Finding

_HELPER_EXEMPT_PREFIXES = ("test_",)
_HELPER_EXEMPT_SUFFIXES = ("_test",)
_HELPER_EXEMPT_STEMS = ("conftest", "__init__", "__main__")


def _fixture_options(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, bool, bool]:
    """Return ``(effective name, autouse, name given by keyword)`` of a fixture function."""
    name, autouse, renamed = node.name, False, False
    for dec in node.decorator_list:
        if not isinstance(dec, ast.Call):
            continue
        for kw in dec.keywords:
            if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                name, renamed = str(kw.value.value), True
            if kw.arg == "autouse" and isinstance(kw.value, ast.Constant) and kw.value.value:
                autouse = True
    return name, autouse, renamed


class _Module:
    """What one file defines and requests."""

    def __init__(self, rel: str, tree: ast.Module) -> None:
        self.rel = rel
        self.fixtures: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str, bool]] = []
        self.requests: Counter[str] = Counter()
        self.fixture_requests: Counter[str] = Counter()
        self.imported: set[str] = set()
        self.has_main = False
        self.plugins: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                self._function(node)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.requests[node.value] += 1
            elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "pytest_plugins" for t in node.targets
            ):
                self.plugins.update(
                    c.value
                    for c in ast.walk(node.value)
                    if isinstance(c, ast.Constant) and isinstance(c.value, str)
                )
            elif isinstance(node, ast.ImportFrom | ast.Import):
                self.imported.update(a.name for a in node.names)
            elif isinstance(node, ast.If) and "main" in ast.dump(node.test):
                self.has_main = True

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        args = node.args
        names = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
        if is_fixture(node):
            name, autouse, renamed = _fixture_options(node)
            # The name= keyword is a string that is not a request.
            if name in names:
                autouse = (
                    True  # an override of a parent or plugin fixture: its callers are elsewhere
                )
            names = [n for n in names if n != name]
            if renamed:
                self.requests[name] -= 1
            self.fixture_requests.update(names)
            self.fixtures.append((node, name, autouse))
        self.requests.update(names)


def _under_conftest(conftest: _Module, other: _Module) -> bool:
    p = PurePosixPath(conftest.rel)
    return p.name == "conftest.py" and PurePosixPath(other.rel).is_relative_to(p.parent)


def _visible(
    definer: _Module, other: _Module, name: str, plugins: set[str], conftests: list[_Module]
) -> bool:
    if other is definer or name in other.imported:
        return True
    # Imported into a conftest, the fixture is registered for that conftest's whole folder.
    if any(name in c.imported and _under_conftest(c, other) for c in conftests):
        return True
    # A module listed in ``pytest_plugins`` registers its fixtures for the whole session.
    dotted = PurePosixPath(definer.rel).with_suffix("").as_posix().replace("/", ".")
    if any(dotted == p or dotted.endswith(f".{p}") or p.endswith(f".{dotted}") for p in plugins):
        return True
    p = PurePosixPath(definer.rel)
    return p.name == "conftest.py" and PurePosixPath(other.rel).is_relative_to(p.parent)


def _is_plugin(mod: _Module, plugins: set[str]) -> bool:
    dotted = PurePosixPath(mod.rel).with_suffix("").as_posix().replace("/", ".")
    return any(dotted == p or dotted.endswith(f".{p}") or p.endswith(f".{dotted}") for p in plugins)


def _requested_by_shared_fixture(
    definer: _Module, name: str, mods: list[_Module], plugins: set[str]
) -> bool:
    """True when a plugin or enclosing-conftest fixture lists ``name`` as an argument.

    pytest resolves a fixture's arguments from the requesting TEST's scope, so a shared
    fixture asking for ``name`` reaches a local definition of it in any module that uses the
    shared fixture.
    """
    return any(
        m.fixture_requests[name] > 0 and (_is_plugin(m, plugins) or _under_conftest(m, definer))
        for m in mods
    )


def _orphan_fixtures(mods: list[_Module]) -> list[Finding]:
    found: list[Finding] = []
    plugins = {p for m in mods for p in m.plugins}
    conftests = [m for m in mods if PurePosixPath(m.rel).name == "conftest.py"]
    for mod in mods:
        for node, name, autouse in mod.fixtures:
            if autouse or _requested_by_shared_fixture(mod, node.name, mods, plugins):
                continue
            if any(
                m.requests[name] > 0
                for m in mods
                if _visible(mod, m, node.name, plugins, conftests)
            ):
                continue
            found.append(
                Finding(
                    "orphan-fixture",
                    mod.rel,
                    node.lineno,
                    node.name,
                    f"fixture {name!r} is requested by no test or fixture in its scope",
                )
            )
    return found


def _is_helper(rel: str) -> bool:
    stem = PurePosixPath(rel).stem
    return not (
        stem in _HELPER_EXEMPT_STEMS
        or stem.startswith(_HELPER_EXEMPT_PREFIXES)
        or stem.endswith(_HELPER_EXEMPT_SUFFIXES)
    )


def _orphan_helpers(sources: dict[str, str], mods: dict[str, _Module]) -> list[Finding]:
    found: list[Finding] = []
    for rel, mod in sorted(mods.items()):
        if not _is_helper(rel) or mod.has_main:
            continue
        stem = re.escape(PurePosixPath(rel).stem)
        pattern = re.compile(rf"\b{stem}\b")
        if any(pattern.search(src) for other, src in sources.items() if other != rel):
            continue
        found.append(
            Finding(
                "orphan-helper",
                rel,
                1,
                PurePosixPath(rel).stem,
                "helper module that no other file names (import, path or string)",
            )
        )
    return found


def find_orphans(sources: dict[str, str]) -> list[Finding]:
    """Return orphan findings for ``sources`` (path relative to the test root -> source)."""
    mods: dict[str, _Module] = {}
    for rel, src in sources.items():
        try:
            mods[rel] = _Module(rel, ast.parse(src))
        except SyntaxError:
            continue
    return [*_orphan_fixtures(list(mods.values())), *_orphan_helpers(sources, mods)]
