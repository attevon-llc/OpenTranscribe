"""Orphan fixtures and helper modules: code under the test tree that nothing uses.

This is a tree-wide check (an orphan is an absence across files), so it runs once over every
file's source instead of per function. A fixture is requested by a parameter name, by a string
(``usefixtures``, ``getfixturevalue``, ``indirect=``), by an import of its function, or it is
autouse. Visibility follows pytest: a ``conftest.py`` fixture is seen below its own folder, any
other fixture only in its own module (or where it is imported). The name test is deliberately
loose (any parameter or string of that name in scope counts), so it errs toward "used".

Cost: every file is reduced to a small picklable ``FileFacts`` (the CLI does that inside its
process pool, next to the per-file detectors), then ``orphans_from_facts`` answers each fixture
through name indexes (modules that request a name) and each helper through a per-file set of the
helper stems it names, so the work grows with the number of references and not with
fixtures x modules or helpers x source bytes.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from audit_tests.common import is_fixture
from audit_tests.findings import Finding

_HELPER_EXEMPT_PREFIXES = ('test_',)
_HELPER_EXEMPT_SUFFIXES = ('_test',)
_HELPER_EXEMPT_STEMS = ('conftest', '__init__', '__main__')
_WORD = re.compile(r'\w+')


def _fixture_options(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, bool, bool]:
    """Return ``(effective name, autouse, name given by keyword)`` of a fixture function."""
    name, autouse, renamed = node.name, False, False
    for dec in node.decorator_list:
        if not isinstance(dec, ast.Call):
            continue
        for kw in dec.keywords:
            if kw.arg == 'name' and isinstance(kw.value, ast.Constant):
                name, renamed = str(kw.value.value), True
            if kw.arg == 'autouse' and isinstance(kw.value, ast.Constant) and kw.value.value:
                autouse = True
    return name, autouse, renamed


@dataclass
class _Module:
    """What one file defines and requests (plain data, so it crosses a process boundary)."""

    rel: str
    #: ``(line, function name, effective name, autouse)`` per fixture.
    fixtures: list[tuple[int, str, str, bool]] = field(default_factory=list)
    requests: Counter[str] = field(default_factory=Counter)
    fixture_requests: Counter[str] = field(default_factory=Counter)
    imported: set[str] = field(default_factory=set)
    has_main: bool = False
    plugins: set[str] = field(default_factory=set)

    @classmethod
    def from_tree(cls, rel: str, tree: ast.Module) -> _Module:
        mod = cls(rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                mod._function(node)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                mod.requests[node.value] += 1
            elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == 'pytest_plugins' for t in node.targets
            ):
                mod.plugins.update(
                    c.value
                    for c in ast.walk(node.value)
                    if isinstance(c, ast.Constant) and isinstance(c.value, str)
                )
            elif isinstance(node, ast.ImportFrom | ast.Import):
                mod.imported.update(a.name for a in node.names)
            elif isinstance(node, ast.If) and 'main' in ast.dump(node.test):
                mod.has_main = True
        return mod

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
            self.fixtures.append((node.lineno, node.name, name, autouse))
        self.requests.update(names)


def _is_helper(rel: str) -> bool:
    stem = PurePosixPath(rel).stem
    return not (
        stem in _HELPER_EXEMPT_STEMS
        or stem.startswith(_HELPER_EXEMPT_PREFIXES)
        or stem.endswith(_HELPER_EXEMPT_SUFFIXES)
    )


class HelperStems:
    """The stems of every helper module, split by how a file can be checked for naming them.

    A word-boundary regex for a stem made only of word characters matches exactly when the stem
    is a whole run of word characters in the file, so those are answered from one tokenisation
    of the file. A stem with any other character (a hyphen, a dot) has boundary rules of its own
    and keeps the regex.
    """

    def __init__(self, rels: Iterable[str]) -> None:
        """Collect the stems of the helper modules among ``rels`` (paths relative to the root)."""
        stems = {PurePosixPath(rel).stem for rel in rels if _is_helper(rel)}
        self.words = frozenset(s for s in stems if _WORD.fullmatch(s))
        self.patterns = {s: re.compile(rf'\b{re.escape(s)}\b') for s in stems - self.words}

    def named_in(self, source: str) -> frozenset[str]:
        """Return the helper stems that ``source`` names."""
        named = self.words.intersection(_WORD.findall(source))
        named |= {s for s, pattern in self.patterns.items() if pattern.search(source)}
        return frozenset(named)


@dataclass
class FileFacts:
    """Everything the tree-wide orphan check needs from one file."""

    module: _Module | None
    named_stems: frozenset[str]


def summarise_source(
    rel: str, source: str, stems: HelperStems, tree: ast.Module | None = None
) -> FileFacts:
    """Reduce one file to ``FileFacts``; ``tree`` is the parse if the caller already has it."""
    module = None
    try:
        parsed = tree if tree is not None else ast.parse(source)
        module = _Module.from_tree(rel, parsed)
    except SyntaxError:
        pass
    return FileFacts(module, stems.named_in(source))


class _Index:
    """Per-module path facts and name indexes, computed once for the whole tree."""

    def __init__(self, mods: list[_Module]) -> None:
        self.mods = mods
        plugins = {p for m in mods for p in m.plugins}
        self.parts = {id(m): PurePosixPath(m.rel).parts for m in mods}
        self.is_conftest = {id(m): PurePosixPath(m.rel).name == 'conftest.py' for m in mods}
        self.conftests = [m for m in mods if self.is_conftest[id(m)]]
        self.conf_dir = {id(m): self.parts[id(m)][:-1] for m in self.conftests}
        self.is_plugin = {
            id(m): self._plugin(PurePosixPath(m.rel).with_suffix('').as_posix(), plugins)
            for m in mods
        }
        self.requesters: dict[str, list[_Module]] = {}
        self.fixture_requesters: dict[str, list[_Module]] = {}
        for m in mods:
            for name, count in m.requests.items():
                if count > 0:
                    self.requesters.setdefault(name, []).append(m)
            for name, count in m.fixture_requests.items():
                if count > 0:
                    self.fixture_requesters.setdefault(name, []).append(m)

    @staticmethod
    def _plugin(path: str, plugins: set[str]) -> bool:
        dotted = path.replace('/', '.')
        return any(
            dotted == p or dotted.endswith(f'.{p}') or p.endswith(f'.{dotted}') for p in plugins
        )

    def under_conftest(self, conftest: _Module, other: _Module) -> bool:
        """True when ``conftest`` is a conftest.py whose folder contains ``other``."""
        if not self.is_conftest[id(conftest)]:
            return False
        folder = self.conf_dir[id(conftest)]
        return self.parts[id(other)][: len(folder)] == folder

    def requested_by_shared_fixture(self, definer: _Module, name: str) -> bool:
        """True when a plugin or enclosing-conftest fixture lists ``name`` as an argument.

        pytest resolves a fixture's arguments from the requesting TEST's scope, so a shared
        fixture asking for ``name`` reaches a local definition of it in any module that uses
        the shared fixture.
        """
        return any(
            self.is_plugin[id(m)] or self.under_conftest(m, definer)
            for m in self.fixture_requesters.get(name, ())
        )

    def visible(
        self, definer: _Module, other: _Module, name: str, importing_conftests: list[_Module]
    ) -> bool:
        """True when ``other`` can see the fixture function ``name`` defined in ``definer``."""
        if other is definer or name in other.imported:
            return True
        # Imported into a conftest, the fixture is registered for that conftest's whole folder.
        if any(self.under_conftest(c, other) for c in importing_conftests):
            return True
        # A module listed in ``pytest_plugins`` registers its fixtures for the whole session.
        if self.is_plugin[id(definer)]:
            return True
        return self.under_conftest(definer, other)


def _orphan_fixtures(index: _Index) -> list[Finding]:
    found: list[Finding] = []
    for mod in index.mods:
        for lineno, func, name, autouse in mod.fixtures:
            if autouse or index.requested_by_shared_fixture(mod, func):
                continue
            importing = [c for c in index.conftests if func in c.imported]
            if any(index.visible(mod, m, func, importing) for m in index.requesters.get(name, ())):
                continue
            found.append(
                Finding(
                    'orphan-fixture',
                    mod.rel,
                    lineno,
                    func,
                    f'fixture {name!r} is requested by no test or fixture in its scope',
                )
            )
    return found


def _orphan_helpers(facts: dict[str, FileFacts]) -> list[Finding]:
    namers: dict[str, set[str]] = {}
    for rel, fact in facts.items():
        for stem in fact.named_stems:
            namers.setdefault(stem, set()).add(rel)
    found: list[Finding] = []
    for rel, fact in sorted(facts.items()):
        mod = fact.module
        if mod is None or not _is_helper(rel) or mod.has_main:
            continue
        stem = PurePosixPath(rel).stem
        if namers.get(stem, set()) - {rel}:
            continue
        found.append(
            Finding(
                'orphan-helper',
                rel,
                1,
                stem,
                'helper module that no other file names (import, path or string)',
            )
        )
    return found


def orphans_from_facts(facts: dict[str, FileFacts]) -> list[Finding]:
    """Return orphan findings from per-file facts (relative path -> facts, in tree order)."""
    mods = [f.module for f in facts.values() if f.module is not None]
    return [*_orphan_fixtures(_Index(mods)), *_orphan_helpers(facts)]


def find_orphans(sources: dict[str, str]) -> list[Finding]:
    """Return orphan findings for ``sources`` (path relative to the test root -> source)."""
    stems = HelperStems(sources)
    return orphans_from_facts(
        {rel: summarise_source(rel, src, stems) for rel, src in sources.items()}
    )
