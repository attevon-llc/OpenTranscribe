#!/usr/bin/env python3
"""Ratchet guard: endpoints nothing calls or tests, and Celery tasks nothing dispatches.

Reads committed files and syntax trees only and imports nothing from the app, so the hook needs
no backend environment.

Endpoints come from ``backend/openapi.json`` (kept current by the ``openapi-snapshot`` hook). An
endpoint has a *caller* when its path (the ``/api`` prefix aside) is named by the frontend source,
by a script or workflow or compose file, or by a docs-site page (a documented external API).
Recorded exceptions are in ``allowlists/usage.txt``. An endpoint has a *test* when a backend test
issues a request for its method and path (``scripts/guards/audit-route-coverage.py`` resolves the URLs;
this guard reuses its matcher).

Tasks come from the ``name=`` of every Celery task decorator under ``backend/app/tasks``, read with
``ast``. A name given as a module constant is resolved in the same module; a task whose name cannot
be resolved exits 2 (fails closed). A task has a caller when ``backend/app`` has a ``.delay``,
``.apply_async``, ``.apply``, ``.s``, ``.si`` or ``.signature`` call on its function, its name
(a literal or a constant, one import hop) passed as an argument to any call (``send_task``,
``signature``, a dispatch helper), a beat entry (``"task": name``) or a ``.tasks[name]`` lookup.
A routing table that merely lists the name is not a caller.

A task has a *test* when some ``test_*.py`` under ``backend/tests`` calls its function (``fn()``,
``fn.run()``, ``fn.apply()``...) or asserts its dispatch (the name in an ``assert`` or an
``assert_called*``/``send_task`` call). A docstring, a table row or a patch target that only names it
is not a test.

Findings are keyed ``<kind>::<subject>`` (kinds: ``endpoint-no-caller``, ``endpoint-no-test``,
``task-no-caller``, ``task-no-test``) in ``baselines/usage.txt``. The baseline only shrinks (BE-7 empties the
endpoint kinds, JOB-3 the task kind).

Usage:
    check_usage.py [--root DIR] [--baseline FILE] [--tighten] [--empty]
    check_usage.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve().parent
_GUARDS = Path('scripts') / 'guards'
_METHODS = ('get', 'post', 'put', 'patch', 'delete')
_WILD = '\x00'
_CALL_ATTRS = frozenset({'delay', 'apply_async', 'apply', 's', 'si', 'signature', 'subtask'})
_TASK_DECORATORS = frozenset({'task', 'shared_task'})
_FRONTEND_SUFFIXES = ('.ts', '.js', '.svelte')
_CALLER_TREES = ('scripts', 'backend/scripts', 'frontend/scripts', '.github', 'monitoring', 'nginx')
_CALLER_SUFFIXES = ('.sh', '.py', '.js', '.mjs', '.yml', '.yaml', '.conf', '.json', '.toml')
_DOC_SUFFIXES = ('.md', '.mdx')
_API_PATH_PATTERN = r'/(?:{roots})(?:/[\w\-./{{}}$<>:]*[\w}}>]|(?![\w\-/]))'
_DOC_CALL = re.compile(r'\b(GET|POST|PUT|PATCH|DELETE)\s+`?(/[\w\-./{}:<>$]*[\w}>])')
_VERB_CALL = re.compile(r'\.(get|post|put|patch|delete)\s*(?:<[^()]*>)?\(\s*$')
_VERB_OPTION = re.compile(r"""method\s*:\s*['"`](get|post|put|patch|delete)['"`]""", re.IGNORECASE)
_CALLER_EXCLUDED = (
    'audit-route-coverage',
    'bench',
    '/perf/',
)  # tools that test routes call nothing
_CONST = re.compile(r'\b([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*(["\'`])(/[^"\'`]*)\2')
# A quoted string stays on its line. A template may break only inside a ``${...}`` placeholder,
# which is the one place a formatter re-wraps it.
_LITERAL = re.compile(
    r"""(["'])(?P<quoted>(?:\\.|(?!\1)[^\n])*)\1|`(?P<template>(?:\\.|\$\{[^`{}]*\}|[^`\n])*)`"""
)
_OPENERS = {')': '(', ']': '[', '}': '{'}
_CALL_SPAN = 600  # characters of one call read on each side of its URL literal
_PLACEHOLDER_REF = re.compile(r'\$\{(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*)\}')
# What a URL holds once its placeholders are wildcards (RFC 3986 section 2).
_URL_TEXT = re.compile(r"[\w\-./~%:@!$&'*+,;=?#\x00]*")
_PLACEHOLDER = re.compile(r'\$\{[^}]*\}|\$\w+|\{[^}/]*\}|<[^>/]*>|(?<=/):\w+')


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as exc:
        msg = f'cannot read {path}: {exc}'
        raise bl.ScanError(msg) from exc


def _files(
    root: Path, tree: str, suffixes: tuple[str, ...], *, optional: bool = False
) -> list[Path]:
    base = root / tree
    if optional and not base.is_dir():
        return []
    if not base.is_dir():
        msg = f'{base} is missing; wrong --root?'
        raise bl.ScanError(msg)
    return sorted(p for p in base.rglob('*') if p.suffix in suffixes and p.is_file())


def _audit_module(root: Path) -> ModuleType:
    """``scripts/guards/audit-route-coverage.py``: the matcher that resolves the URLs tests call."""
    path = root / 'scripts' / 'guards' / 'audit-route-coverage.py'
    if not path.is_file():
        msg = f'{path} is missing; wrong --root?'
        raise bl.ScanError(msg)
    spec = importlib.util.spec_from_file_location('_usage_route_coverage', path)
    if spec is None or spec.loader is None:
        msg = f'cannot load {path}'
        raise bl.ScanError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def endpoints(root: Path) -> list[tuple[str, str]]:
    """``(METHOD, path)`` for every operation in ``backend/openapi.json``."""
    try:
        paths = json.loads(_read(root / 'backend' / 'openapi.json'))['paths']
    except (ValueError, KeyError, TypeError) as exc:
        msg = f'backend/openapi.json is not a usable OpenAPI file: {exc}'
        raise bl.ScanError(msg) from exc
    found = [
        (m.upper(), p)
        for p, item in paths.items()
        for m in item
        if m in _METHODS and isinstance(item, dict)
    ]
    if not found:
        msg = 'backend/openapi.json lists no operations'
        raise bl.ScanError(msg)
    return found


def _segments(path: str) -> tuple[str, ...]:
    """Path segments with each placeholder (``{id}``, ``${x}``, ``<id>``, ``:id``) as a wildcard."""
    text = _PLACEHOLDER.sub(_WILD, path.split('?')[0])
    segs = text.rstrip('/').split('/')
    # a trailing placeholder glued to a name (`/files${query}`) is a query string, not a segment
    if len(segs) > 1 and segs[-1] != _WILD and segs[-1].endswith(_WILD):
        segs[-1] = segs[-1].rstrip(_WILD)
    return tuple(segs)


def _api_segments(path: str) -> tuple[str, ...]:
    segs = _segments(path)
    return segs if segs[:2] == ('', 'api') else ('', 'api', *segs[1:])


def _is_param(seg: str) -> bool:
    return seg.startswith('{') and seg.endswith('}')


def _matches(route: tuple[str, ...], candidate: tuple[str, ...], *, strict: bool = False) -> bool:
    """Same shape; a wildcard stands only for a parameter. ``strict``: a literal never does."""
    if len(route) != len(candidate):
        return False
    for r_seg, c_seg in zip(route, candidate, strict=True):
        if _WILD in c_seg:
            if not _is_param(r_seg):
                return False
        elif _is_param(r_seg):
            if strict:
                return False
        elif r_seg != c_seg:
            return False
    return True


def _literal_over_param(route: tuple[str, ...], candidate: tuple[str, ...]) -> int:
    """How many parameters of ``route`` a literal segment of ``candidate`` stands in for."""
    return sum(1 for r, c in zip(route, candidate, strict=True) if _is_param(r) and _WILD not in c)


class _Named:
    """Paths the repo names, each with the HTTP method it names it with (``None`` = unknown).

    Whole paths, and tails whose leading base is a variable. A literal never satisfies a route
    parameter when a route spells that literal (``/tasks/recover`` is not ``/tasks/{task_id}``),
    and a one-segment tail must be the literal last segment of a route.
    """

    def __init__(self) -> None:
        self.whole: set[tuple[str | None, tuple[str, ...]]] = set()
        self.tails: set[tuple[str | None, tuple[str, ...]]] = set()

    def add_literal(
        self, body: str, consts: dict[str, list[str]], method: str | None = None
    ) -> None:
        """Record one string or template literal of the frontend source.

        A base constant with more than one preceding definition stands for the nearest one.
        """
        texts = [body]
        for name in dict.fromkeys(_PLACEHOLDER_REF.findall(body)):
            if name in consts:
                texts = [
                    t.replace(m, v)
                    for t in texts
                    for m in re.findall(r'\$\{(?:[A-Za-z_]\w*\.)*' + name + r'\}', t)[:1]
                    for v in consts[name]
                ] or texts
        for text in texts:
            self._add(text, method)

    def _add(self, text: str, method: str | None) -> None:
        if not _URL_TEXT.fullmatch(_PLACEHOLDER.sub(_WILD, text)):
            return  # a label such as "${name} (${done}/${total})" is not a URL
        if text.startswith('/') and len(text) > 1:
            self.whole.add((method, _api_segments(text)))
        elif text.startswith('${') and '}/' in text:
            tail = _segments('/' + text.split('}/', 1)[1])[1:]
            if any(seg and seg != _WILD for seg in tail):
                self.tails.add((method, tail))

    def matching(
        self, routes: list[tuple[str, tuple[str, ...]]]
    ) -> set[tuple[str, tuple[str, ...]]]:
        """The ``(method, route)`` pairs some recorded path can be the call of."""
        credited: set[tuple[str, tuple[str, ...]]] = set()
        for method, cand in self.whole:
            same = [r for _, r in routes if _matches(r, cand)]
            best = min((_literal_over_param(r, cand) for r in same), default=0)
            credited.update(
                (m, r)
                for m, r in routes
                if method in (None, m)
                and _matches(r, cand)
                and _literal_over_param(r, cand) == best
            )
        for method, tail in self.tails:
            credited.update(
                (m, r)
                for m, r in routes
                if method in (None, m)
                and len(r) > len(tail)
                and _matches(r[-len(tail) :], tail, strict=len(tail) == 1)
            )
        return credited


def _enclosing(text: str, start: int, end: int) -> str | None:
    """The arguments of the call, or the object literal, a literal at ``start:end`` sits in."""
    depth: list[str] = []
    opener = -1
    for i in range(start - 1, max(start - _CALL_SPAN, 0) - 1, -1):
        ch = text[i]
        if ch in _OPENERS:
            depth.append(_OPENERS[ch])
        elif ch in '([{':
            if not depth:
                opener = i
                break
            if depth.pop() != ch:
                return None
    if opener < 0:
        return None
    if text[opener] == '{' and text[max(opener - 80, 0) : opener].rstrip()[-1:] not in tuple(
        '(,=:['
    ):
        return None  # a block of statements, not an object literal
    close = {v: k for k, v in _OPENERS.items()}[text[opener]]
    for i in range(end, min(end + _CALL_SPAN, len(text))):
        ch = text[i]
        if ch in '([{':
            depth.append(ch)
        elif ch in _OPENERS:
            if not depth:
                return text[opener:i] if ch == close else None
            if depth.pop() != _OPENERS[ch]:
                return None
    return None


def _literal_method(text: str, start: int, end: int) -> str | None:
    """The HTTP verb a literal is the URL of: ``axios.get(<literal>`` or ``method: 'post'``.

    The verb is read from the whole call, which a formatter may spread over several lines.
    """
    if m := _VERB_CALL.search(text, max(start - _CALL_SPAN, 0), start):
        return m[1].upper()
    line_start = text.rfind('\n', 0, start) + 1
    line_end = text.find('\n', end)
    line = text[line_start : len(text) if line_end < 0 else line_end]
    for scope in (_enclosing(text, start, end), line):
        if scope and (m := _VERB_OPTION.search(scope)):
            return m[1].upper()
    return None


def _frontend_literals(text: str, named: _Named) -> None:
    """Record every string and template literal of one frontend file."""
    line_consts: list[tuple[int, str, str]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        line_consts.extend((offset, m[1], m[3]) for m in _CONST.finditer(line))
        offset += len(line)
    consts: dict[str, list[str]] = {}
    pending = iter(line_consts)
    nxt = next(pending, None)
    for lit in _LITERAL.finditer(text):
        while nxt and nxt[0] <= lit.start():
            consts[nxt[1]] = [nxt[2]]  # the nearest definition on this line or above it
            nxt = next(pending, None)
        body = lit['quoted'] if lit['template'] is None else lit['template']
        named.add_literal(body, consts, _literal_method(text, lit.start(), lit.end()))


def called_paths(root: Path, roots: tuple[str, ...]) -> _Named:
    """Paths named by the frontend source, scripts, workflows, compose files and docs pages."""
    named = _Named()
    frontend = [
        p
        for p in _files(root, 'frontend/src', _FRONTEND_SUFFIXES)
        if 'generated' not in p.parts and '.test.' not in p.name and 'test-mocks' not in p.parts
    ]
    for path in frontend:
        _frontend_literals(_read(path), named)
    token = re.compile(_API_PATH_PATTERN.format(roots='|'.join(roots)))
    others = [
        p
        for tree in _CALLER_TREES
        for p in _files(root, tree, _CALLER_SUFFIXES, optional=True)
        if not any(x in p.relative_to(root).as_posix() for x in _CALLER_EXCLUDED)
    ]
    others += sorted(root.glob('docker-compose*.yml')) + sorted(
        root.glob('deploy/compose/**/docker-compose*.yml')
    )
    others += [p for p in (root / 'opentr.sh', root / 'opentranscribe.sh') if p.is_file()]
    docs = _files(root, 'docs-site/docs', _DOC_SUFFIXES)
    for path in [*others, *docs]:
        named.whole.update((None, _segments(m)) for m in token.findall(_read(path)))
    for path in docs:  # ``POST /search/repair-indices``: a method and a path, with or without /api
        for method, doc_path in _DOC_CALL.findall(_read(path)):
            named.whole.add((method, _api_segments(doc_path)))
    return named


def tested(root: Path, roots: tuple[str, ...]) -> dict[int, list[Any]]:
    """Request evidence per path length from the backend tests (``audit-route-coverage``).

    Only files that spell one of the routes' first segments (``/api``, ``/scim``) are parsed: a
    request to a route has to name it somewhere in the file.
    """
    needles = tuple(f'/{r}' for r in roots)
    audit = _audit_module(root)
    evidence: dict[int, list[Any]] = {}
    for file in _files(root, 'backend/tests', ('.py',)):
        text = _read(file)
        if not any(n in text for n in needles):
            continue
        try:
            items = audit._evidence_from_source(text, backend=root / 'backend')
        except SyntaxError as exc:
            msg = f'{file} does not parse: {exc}'
            raise bl.ScanError(msg) from exc
        for item in items:
            evidence.setdefault(len(item[1]), []).append(item)
    return evidence


def endpoint_findings(root: Path) -> dict[str, int]:
    """``endpoint-no-caller`` and ``endpoint-no-test`` findings."""
    audit = _audit_module(root)
    found_endpoints = endpoints(root)
    roots = tuple(sorted({p.split('/')[1] for _, p in found_endpoints}))
    named = called_paths(root, roots)
    evidence = tested(root, roots)
    routes = [(m, tuple(p.rstrip('/').split('/'))) for m, p in found_endpoints]
    called = named.matching(routes)
    found: dict[str, int] = {}
    for method, path in found_endpoints:
        route = tuple(path.rstrip('/').split('/'))
        if (method, route) not in called:
            found[f'endpoint-no-caller::{method} {path}'] = 1
        if not audit._covered(method, path, evidence):
            found[f'endpoint-no-test::{method} {path}'] = 1
    return found


# --- Celery tasks ------------------------------------------------------------------------------


def _module_constants(tree: ast.Module) -> dict[str, str]:
    consts: dict[str, str] = {}
    for node in tree.body:
        target, value = None, None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        if (
            isinstance(target, ast.Name)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            consts[target.id] = value.value
    return consts


class _Constants:
    """String constants a module can name: its own, plus those it imports from ``app.*``."""

    def __init__(self, root: Path) -> None:
        self._app = root / 'backend'
        self._cache: dict[str, dict[str, str]] = {}

    def _of_module(self, dotted: str) -> dict[str, str]:
        if dotted not in self._cache:
            base = self._app / dotted.replace('.', '/')
            consts: dict[str, str] = {}
            for candidate in (base.with_suffix('.py'), base / '__init__.py'):
                if candidate.is_file():
                    try:
                        consts = _module_constants(ast.parse(_read(candidate)))
                    except SyntaxError as exc:
                        msg = f'{candidate} does not parse: {exc}'
                        raise bl.ScanError(msg) from exc
                    break
            self._cache[dotted] = consts
        return self._cache[dotted]

    def for_module(self, tree: ast.Module) -> dict[str, str]:
        """Own constants and ``from app.x import NAME`` constants (one import hop, any scope)."""
        consts = _module_constants(tree)
        for node in ast.walk(tree):  # a function-local import names a constant too
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('app.'):
                theirs = self._of_module(node.module)
                for item in node.names:
                    if item.name in theirs:
                        consts.setdefault(item.asname or item.name, theirs[item.name])
        return consts


def _is_task_decorator(deco: ast.expr) -> ast.Call | None:
    if not isinstance(deco, ast.Call):
        return None
    func = deco.func
    attr = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', '')
    return deco if attr in _TASK_DECORATORS else None


def task_defs(root: Path, constants: _Constants) -> dict[str, str]:
    """``task name -> "path::function"`` for every task decorator under ``backend/app/tasks``."""
    defs: dict[str, str] = {}
    for file in _files(root, 'backend/app/tasks', ('.py',)):
        rel = file.relative_to(root).as_posix()
        try:
            tree = ast.parse(_read(file))
        except SyntaxError as exc:
            msg = f'{rel} does not parse: {exc}'
            raise bl.ScanError(msg) from exc
        consts = constants.for_module(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for deco in filter(None, map(_is_task_decorator, node.decorator_list)):
                name = _task_name(deco, consts)
                if name is None:
                    msg = f'{rel}::{node.name}: the task name cannot be resolved from its decorator'
                    raise bl.ScanError(msg)
                defs[name] = f'{rel}::{node.name}'
    if not defs:
        msg = 'no Celery task decorator found under backend/app/tasks; wrong --root?'
        raise bl.ScanError(msg)
    return defs


def _task_name(deco: ast.Call, consts: dict[str, str]) -> str | None:
    for kw in deco.keywords:
        if kw.arg != 'name':
            continue
        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
        if isinstance(kw.value, ast.Name):
            return consts.get(kw.value.id)
    return None


class _Callers(ast.NodeVisitor):
    """What one module dispatches: task function names, and task names given as strings."""

    def __init__(self, consts: dict[str, str]) -> None:
        self.consts = consts
        self.functions: set[str] = set()
        self.names: set[str] = set()
        self.alias: dict[str, str] = {}

    def _string(self, node: ast.expr | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return self.consts.get(node.id)
        return None

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for item in node.names:
            if item.asname:
                self.alias[item.asname] = item.name

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_def(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_def(node)

    def _visit_def(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        # the decorator that defines a task passes its own name; that is not a dispatch
        for deco in node.decorator_list:
            if _is_task_decorator(deco) is None:
                self.visit(deco)
        self.generic_visit_body(node)

    def generic_visit_body(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for child in (*node.args.defaults, *node.body):
            self.visit(child)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        # ``task.delay(...)`` and ``enqueue=task.delay`` (the callable handed on) both dispatch
        if node.attr in _CALL_ATTRS:
            self._record_function(node.value)
        self.generic_visit(node)

    def _record_function(self, base: ast.expr) -> None:
        name = base.attr if isinstance(base, ast.Attribute) else getattr(base, 'id', None)
        if name:
            self.functions.add(self.alias.get(name, name))

    def visit_Call(self, node: ast.Call) -> None:
        for arg in (*node.args, *(kw.value for kw in node.keywords)):
            if s := self._string(arg):
                self.names.add(s)
            elif isinstance(arg, ast.Name):  # the task object handed to a queueing helper
                self.functions.add(self.alias.get(arg.id, arg.id))
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        for key, value in zip(node.keys, node.values, strict=True):
            if isinstance(key, ast.Constant) and key.value == 'task' and (s := self._string(value)):
                self.names.add(s)
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        base = node.value
        if (
            isinstance(base, ast.Attribute)
            and base.attr == 'tasks'
            and (s := self._string(node.slice))
        ):
            self.names.add(s)
        self.generic_visit(node)


def task_findings(root: Path) -> dict[str, int]:
    """``task-no-caller`` findings: tasks nothing in ``backend/app`` dispatches."""
    constants = _Constants(root)
    defs = task_defs(root, constants)
    functions: set[str] = set()
    names: set[str] = set()
    for file in _files(root, 'backend/app', ('.py',)):
        try:
            tree = ast.parse(_read(file))
        except SyntaxError as exc:
            msg = f'{file} does not parse: {exc}'
            raise bl.ScanError(msg) from exc
        visitor = _Callers(constants.for_module(tree))
        visitor.visit(tree)
        functions |= visitor.functions
        names |= visitor.names
    found = {
        f'task-no-caller::{name}': 1
        for name, where in sorted(defs.items())
        if name not in names and where.rsplit('::', 1)[1] not in functions
    }
    found.update(_untested_tasks(root, defs))
    return found


_RUN_ATTRS = _CALL_ATTRS | frozenset({'run', 'retry', '__call__'})
_DISPATCH_ASSERTS = frozenset(
    {
        'assert_called_once_with',
        'assert_called_with',
        'assert_any_call',
        'assert_has_calls',
        'send_task',
    }
)


class _Exercised(ast.NodeVisitor):
    """What one test file exercises: functions it calls or runs, task names it asserts on.

    A docstring, a table row, a ``monkeypatch.setattr`` target or a fake that only names a task is
    not a test of it. A test calls the task (``fn()``, ``fn.run()``, ``fn.apply()``), or asserts
    its dispatch (the name in an ``assert`` or an ``assert_called*``/``send_task`` call).
    """

    def __init__(self) -> None:
        self.functions: set[str] = set()
        self.names: set[str] = set()

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name):
            self.functions.add(func.id)
        elif isinstance(func, ast.Attribute):
            self.functions.add(func.attr)
            if func.attr in _RUN_ATTRS:
                base = func.value
                if isinstance(base, ast.Name):
                    self.functions.add(base.id)
                elif isinstance(base, ast.Attribute):
                    self.functions.add(base.attr)
            if func.attr in _DISPATCH_ASSERTS:
                self._strings(node)
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        self._strings(node)
        self.generic_visit(node)

    def _strings(self, node: ast.AST) -> None:
        self.names.update(
            n.value
            for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        )


def _exercised(root: Path) -> _Exercised:
    found = _Exercised()
    for path in _files(root, 'backend/tests', ('.py',)):
        if not path.name.startswith('test_'):
            continue
        try:
            found.visit(ast.parse(_read(path)))
        except SyntaxError as exc:
            msg = f'{path} does not parse: {exc}'
            raise bl.ScanError(msg) from exc
    return found


def _untested_tasks(root: Path, defs: dict[str, str]) -> dict[str, int]:
    """``task-no-test`` findings: tasks no backend test calls, runs or asserts the dispatch of."""
    seen = _exercised(root)
    return {
        f'task-no-test::{name}': 1
        for name, where in sorted(defs.items())
        if name not in seen.names and where.rsplit('::', 1)[1] not in seen.functions
    }


def scan(root: Path) -> dict[str, int]:
    """Every finding of the guard, keyed ``<kind>::<subject>``, less the recorded exceptions."""
    allowed = bl.load_allowlist(root / _GUARDS / 'allowlists' / 'usage.txt')
    found = {**endpoint_findings(root), **task_findings(root)}
    stale = sorted(k for k in allowed if k not in found)
    if stale:
        msg = f'allowlists/usage.txt has entries with no finding left (delete them): {stale}'
        raise bl.ScanError(msg)
    return {k: v for k, v in found.items() if k not in allowed}


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return the process exit code (0 ok, 1 findings, 2 unusable input)."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker='opentr.sh',
        baseline_name='usage.txt',
        scan=scan,
        unit='usage finding(s)',
        heading='endpoints or tasks nothing uses:',
        ok_message=lambda f: f'usage ratchet ok: {len(f)} baselined finding(s)',
    )


if __name__ == '__main__':
    sys.exit(main())
