#!/usr/bin/env python3
"""Ratchet guard: every SQL site of the repository layer is named by a plan test.

A *site* is a public top-level function, public method of a public class, or public module
constant of a repository-layer module that holds SQL: a string with an upper-case SQL verb (not a
docstring), a ``sqlalchemy`` ``select/insert/update/delete/text`` call, or a ``.query``, ``.execute``,
``.scalars`` or ``.scalar`` call with an argument, or ``session.get(Model, ...)``. The layer
(``app/db/CLAUDE.md``): ``backend/app/db/**`` except ``schema_detect/``, any ``*_queries.py``,
``*_query.py``, ``queries.py`` or ``repository.py`` module and any ``repository/`` package.
``app/models`` is not the layer.

A site is *covered* when a test file under ``backend/tests`` that imports ``app_plan`` (the shared
plan helper, ``from app_plan import ...`` or ``import app_plan``) names it: imports it or reads it
as an attribute, following re-exports up to 5 hops. A method counts as named when its class is, as
the class is the only way a test reaches it. An ordinary test that calls the function is not a plan
test. Private helpers are reached through their public site. Naming a site is a necessary, not a
sufficient, proof of a good plan; the plan helper itself asserts the plan.

Uncovered sites per module live in ``baselines/plan_coverage.txt``
(``path<TAB>uncovered<TAB>reason``) and only shrink. It shares ``_baseline.py`` and ``_ast_scan.py`` with the other guards.

Usage::

    check_plan_coverage.py [--root DIR] [--baseline FILE]
    check_plan_coverage.py --tighten
    check_plan_coverage.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _ast_scan
import _baseline as bl

_HERE = Path(__file__).resolve().parent
_APP = 'backend/app/'
_TESTS = 'backend/tests/'
_SQL_VERB = re.compile(r'\b(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|WITH)\b')
_BUILDERS = frozenset({'select', 'insert', 'update', 'delete', 'text'})
_EXECUTE_CALLS = frozenset({'query', 'execute', 'scalars', 'scalar'})
_MAX_HOPS = 5
_PLAN_HELPER = 'app_plan'
_QUERY_NAMES = ('queries.py', 'repository.py')
_QUERY_SUFFIXES = ('_queries.py', '_query.py')


def is_layer(rel: str) -> bool:
    """Whether the repo-relative path is a repository-layer module (``app/db/CLAUDE.md``)."""
    if not rel.startswith(_APP) or not rel.endswith('.py'):
        return False
    inner = rel[len(_APP) :]
    if inner.startswith(('models/', 'db/schema_detect/')):
        return False
    name = inner.rsplit('/', 1)[-1]
    return (
        inner.startswith('db/')
        or name in _QUERY_NAMES
        or name.endswith(_QUERY_SUFFIXES)
        or 'repository' in inner.split('/')[:-1]
    )


def module_name(rel: str) -> str:
    """Dotted import name: ``backend/app/x/y.py`` -> ``app.x.y``; tests keep their own path."""
    parts = rel.removesuffix('.py').split('/')
    if parts[0] == 'backend':
        parts = parts[1:]
    return '.'.join(parts[:-1] if parts[-1] == '__init__' else parts)


def _is_sql_call(call: ast.Call, origins: dict[str, str]) -> bool:
    dotted = _ast_scan.dotted(call.func, origins)
    if dotted and dotted.startswith('sqlalchemy') and dotted.rsplit('.', 1)[-1] in _BUILDERS:
        return True
    if not isinstance(call.func, ast.Attribute) or not (call.args or call.keywords):
        return False
    if call.func.attr in _EXECUTE_CALLS:
        return True
    # session.get(Model, pk); a bare dict.get(key) is not SQL.
    return (
        call.func.attr == 'get'
        and len(call.args) >= 2
        and isinstance(call.args[0], ast.Name | ast.Attribute)
        and (call.args[0].id if isinstance(call.args[0], ast.Name) else call.args[0].attr)[
            :1
        ].isupper()
    )


def _holds_sql(node: ast.AST, origins: dict[str, str], skip: set[int]) -> bool:
    for sub in ast.walk(node):
        if id(sub) not in skip and isinstance(sub, ast.Constant | ast.JoinedStr):
            text = _ast_scan.string_text(sub)
            if text and _SQL_VERB.search(text):
                return True
        if isinstance(sub, ast.Call) and _is_sql_call(sub, origins):
            return True
    return False


def sites_of(source: str, rel: str, tree: ast.Module | None = None) -> list[str]:
    """``module:name`` (``module:Class.method`` for methods) of every SQL site of one module."""
    tree = tree or ast.parse(source, filename=rel)
    module = module_name(rel)
    origins = _ast_scan.import_origins(tree, module, is_package=rel.endswith('/__init__.py'))
    skip = _ast_scan.docstring_ids(tree)
    found: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith('_'):
            found.extend(
                f'{module}:{node.name}.{m.name}'
                for m in node.body
                if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef)
                and not m.name.startswith('_')
                and _holds_sql(m, origins, skip)
            )
            continue
        names: list[str] = []
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        found.extend(
            f'{module}:{n}'
            for n in names
            if not n.startswith('_') and _holds_sql(node, origins, skip)
        )
    return found


def _is_plan_test(origins: dict[str, str]) -> bool:
    return any(
        o == _PLAN_HELPER or o.startswith(_PLAN_HELPER + '.') or f'.{_PLAN_HELPER}' in o
        for o in origins.values()
    )


def _references(tree: ast.AST, origins: dict[str, str]) -> set[str]:
    refs = set(origins.values())
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            dotted = _ast_scan.dotted(node, origins)
            if dotted:
                refs.add(dotted)
    return refs


class _Reexports:
    """Imports of an app module by dotted name, parsed on first lookup (``None``: not an app module).

    Only the few modules a plan test reaches through are ever looked up, so the other ~1,700
    app modules are never parsed for this.
    """

    def __init__(self, root: Path, files: dict[str, str]) -> None:
        self._root = root
        self._files = files
        self._cache: dict[str, dict[str, str]] = {}

    def of(self, module: str) -> dict[str, str]:
        if module not in self._cache:
            rel = self._files.get(module)
            if rel is None:
                self._cache[module] = {}
            else:
                self._cache[module] = _ast_scan.import_origins(
                    _parse(_read(self._root, rel), rel),
                    module,
                    is_package=rel.endswith('/__init__.py'),
                )
        return self._cache[module]


def _resolve(ref: str, reexports: _Reexports) -> str:
    for _ in range(_MAX_HOPS):
        module, _, name = ref.rpartition('.')
        target = reexports.of(module).get(name)
        if target is None:
            break
        ref = target
    return ref


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding='utf-8')
    except (UnicodeDecodeError, OSError) as exc:
        msg = f'{rel} cannot be read, so its plan coverage is unchecked: {exc}'
        raise bl.ScanError(msg) from exc


def _parse(source: str, rel: str) -> ast.Module:
    try:
        return ast.parse(source, filename=rel)
    except SyntaxError as exc:
        msg = f'{rel} cannot be parsed, so its plan coverage is unchecked: {exc}'
        raise bl.ScanError(msg) from exc


def _layer_sites(job: tuple[str, str]) -> list[str]:
    """SQL sites of one ``(root, layer module)``. Module level, so a pool worker can run it."""
    root, rel = job
    source = _read(Path(root), rel)
    return sites_of(source, rel, _parse(source, rel))


def _plan_test_refs(job: tuple[str, str]) -> set[str]:
    """What one ``(root, test file)`` names, empty unless it is a plan test."""
    root, rel = job
    source = _read(Path(root), rel)
    if _PLAN_HELPER not in source:
        return set()
    tree = _parse(source, rel)
    origins = _ast_scan.import_origins(
        tree, module_name(rel), is_package=rel.endswith('/__init__.py')
    )
    return _references(tree, origins) if _is_plan_test(origins) else set()


def scan(root: Path) -> dict[str, int]:
    """``{path: uncovered public SQL sites}`` for every layer module with at least one."""
    app_files = _ast_scan.python_files(root, _APP)
    layer = [rel for rel in app_files if is_layer(rel)]
    layer_sites = _ast_scan.map_files(_layer_sites, [(str(root), rel) for rel in layer])
    sites = dict(zip(layer, layer_sites, strict=True))
    tests = _ast_scan.python_files(root, _TESTS)
    refs: set[str] = set()
    for found_refs in _ast_scan.map_files(_plan_test_refs, [(str(root), rel) for rel in tests]):
        refs |= found_refs
    reexports = _Reexports(root, {module_name(r): r for r in app_files})
    named = {_resolve(r, reexports) for r in refs}
    found: dict[str, int] = {}
    for rel, names in sites.items():
        missing = [s for s in names if not _is_named(s, named)]
        if missing:
            found[rel] = len(missing)
    return found


def _is_named(site: str, named: set[str]) -> bool:
    module, _, name = site.partition(':')
    dotted = f'{module}.{name}'
    return dotted in named or ('.' in name and dotted.rsplit('.', 1)[0] in named)


def main(argv: list[str] | None = None) -> int:
    """Run the ratchet; exit 0 clean, 1 on a violation, 2 on an unusable scan."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='backend/app',
        baseline_name='plan_coverage.txt',
        allowlist_name='plan_coverage.txt',
        scan=scan,
        unit='uncovered SQL site(s)',
        heading=(
            'a SQL site of the repository layer that no plan test names. Add a test that imports '
            'app_plan and the function (never a line to baselines/plan_coverage.txt):'
        ),
        ok_message=lambda f: (
            f'plan coverage ok: {sum(f.values())} uncovered site(s) in {len(f)} modules'
        ),
    )


if __name__ == '__main__':
    sys.exit(main())
