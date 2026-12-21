#!/usr/bin/env python3
"""Query-bounds ratchet: every page has a total order, every read has a bound, no query per row.

Three rules, read with ``ast`` (a statement is followed through the variables of its function, so
``stmt = select(M)`` then ``stmt = stmt.limit(n)`` then ``db.execute(stmt)`` is one statement).
Baseline key: ``path (rule)``.

1. ``unordered_page``: a statement with ``.limit(``, ``.offset(`` or ``.fetch(`` whose ORDER BY is
   missing or names no unique key (``id``/``uuid``, a ``*Keyset.order_by()`` splat or
   ``func.random()``). PostgreSQL gives no row order without ORDER BY, and a tie on a non-unique
   key can return rows in a different order on every run, so a page can repeat or lose a row
   ("If ORDER BY is not used, ... an unpredictable subset of rows", PostgreSQL docs, Limit and
   Offset). Existence probes (``select(1)``, ``literal(...)``, ``exists()``) are exempt.
2. ``unbounded_read``: ``.all()`` or ``.fetchall()`` of a statement with no WHERE/HAVING, no
   LIMIT and no ``yield_per``: it loads every row of the table, and the table grows.
3. ``query_in_loop``: a session call (``db.query``, ``db.execute``, ``db.scalars``, ``db.scalar``,
   ``db.get``, ``db.refresh``) or a call into a repository module that is handed the session,
   inside a ``for`` body or a comprehension: one statement per row. Not read in ``app/tasks``,
   ``app/scripts``, ``app/startup`` or ``app/db`` (batch work, not request paths). A loop over a
   fixed handful of items is a finding too; baseline it with the reason, or fetch once.

Fix a finding by ordering on ``(..., id)`` / paging through ``app/db/keyset.py``, by bounding the
read (cursor page, ``limit`` and a counted truncated flag, or an aggregate), or by one set-based
query (``IN`` / ``ANY`` / ``selectinload``). Never add a baseline line to hide a new site.
``app/scripts`` (operator CLIs) is out of scope for rules 1-2 as well.

Usage:
    check_query_bounds.py [--root DIR] [--baseline FILE] [--tighten]
    check_query_bounds.py --write-baseline --reason TEXT [--force]
    check_query_bounds.py --sites [ROOT]      # every finding as path:line (rule)
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _ast_scan
import _baseline
import _verdict_cache
import check_sql_layer

APP_DIR = 'backend/app'
SCRIPTS_DIR = 'backend/app/scripts/'
LOOP_EXEMPT = (
    'backend/app/tasks/',
    SCRIPTS_DIR,
    'backend/app/startup/',
    'backend/app/db/',
)

RULE_PAGE = 'unordered_page'
RULE_READ = 'unbounded_read'
RULE_LOOP = 'query_in_loop'
RULES = (RULE_PAGE, RULE_READ, RULE_LOOP)

_EXECUTE = frozenset({'execute', 'scalars', 'scalar', 'stream', 'stream_scalars'})
_PAGE = frozenset({'limit', 'offset', 'fetch'})
_ALL = frozenset({'all', 'fetchall'})
_BOUND = frozenset({'limit', 'fetch', 'yield_per', 'where', 'filter', 'filter_by', 'having'})
# ``task_id`` is the primary key of the two tables that order on it (``FilePipelineTiming``,
# ``PrivacyPurgePending``).
_UNIQUE = frozenset({'id', 'uuid', 'task_id'})
# ``(model, column)`` unique inside the parent every read of it filters on, by a composite unique
# constraint: ``LiveSessionCheckpoint.seq`` (``uq_live_session_checkpoint_seq`` on
# ``(live_session_id, seq)``). A trailing ``id`` after it defeats that index's order.
_SCOPED_UNIQUE = frozenset({('LiveSessionCheckpoint', 'seq')})
_DIRECTION = frozenset({'desc', 'asc', 'nulls_last', 'nulls_first'})
_SESSION_CALLS = frozenset({'query', 'execute', 'scalars', 'scalar', 'refresh', 'get'})
_SESSIONS = frozenset({'db', 'session', 'sess', 'self.db', 'self.session', 'self._db', 'conn'})
_TEXT_UNIQUE = re.compile(r'\b(?:id|uuid)\b', re.IGNORECASE)
# Text prefilter: a module that matches neither is never walked (``test_guard_query_bounds`` checks
# the whole tree agrees).
_MAYBE_STATEMENT = re.compile(r'(?:\bselect|\.query)\(')
_MAYBE_LOOP = re.compile(
    r'\b(?:db|session|sess|conn)\.(?:query|execute|scalars|scalar|refresh|get)\(|_queries|\bqueries\b|repository'
)
_LOOP_WORD = re.compile(r'\bfor\b')


@dataclass
class _Stmt:
    """What is known of one SQL statement expression: its chained calls and its root."""

    calls: list[tuple[str, ast.Call]] = field(default_factory=list)
    is_stmt: bool = False
    root_args: list[ast.expr] = field(default_factory=list)

    def merge(self, other: _Stmt) -> None:
        self.calls.extend(other.calls)
        self.is_stmt = self.is_stmt or other.is_stmt
        self.root_args.extend(other.root_args)

    def names(self) -> set[str]:
        return {name for name, _ in self.calls}

    def first(self, name: str) -> ast.Call | None:
        return next((c for n, c in self.calls if n == name), None)


def _describe(node: ast.expr, env: dict[str, _Stmt], origins: dict[str, str]) -> _Stmt:
    """Follow a method chain down to its root; fold in an executed argument and a named statement."""
    out = _Stmt()
    while True:
        if isinstance(node, ast.Await):
            node = node.value
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                out.calls.append((func.attr, node))
                if func.attr in _EXECUTE and node.args:
                    out.merge(_describe(node.args[0], env, origins))
                if func.attr == 'query' and node.args and _is_model_arg(node.args[0], origins):
                    out.is_stmt = True
                    out.root_args.extend(node.args)
            if _is_select(func, origins):
                out.is_stmt = True
                out.root_args.extend(node.args)
                return out
            if not isinstance(func, ast.Attribute):
                return out
            node = func.value
        elif isinstance(node, ast.Attribute):
            node = node.value
        else:
            if isinstance(node, ast.Name) and node.id in env:
                out.merge(env[node.id])
            return out


def _is_model_arg(arg: ast.expr, origins: dict[str, str]) -> bool:
    """``db.query(Model)`` / ``db.query(Model.col)`` / ``db.query(func.count())``, not a search client."""
    if isinstance(arg, ast.Call):
        arg = arg.func
    name = _ast_scan.dotted(arg, origins)
    return name is not None and name.startswith(('app.models', 'sqlalchemy'))


def _is_select(func: ast.expr, origins: dict[str, str]) -> bool:
    name = _ast_scan.dotted(func, origins)
    return name is not None and name.startswith('sqlalchemy.') and name.endswith('.select')


def _unwrap(arg: ast.expr) -> ast.expr:
    """``X.id.desc()`` / ``desc(X.id)`` / ``X.id.nulls_last()`` -> ``X.id``."""
    while isinstance(arg, ast.Call):
        func = arg.func
        if isinstance(func, ast.Attribute) and func.attr in _DIRECTION and not arg.args:
            arg = func.value
        elif arg.args and (getattr(func, 'id', None) or getattr(func, 'attr', None)) in _DIRECTION:
            arg = arg.args[0]
        else:
            break
    return arg


def _is_unique_key(arg: ast.expr) -> bool:
    arg = _unwrap(arg)
    if isinstance(arg, ast.Starred):
        return True
    if isinstance(arg, ast.Attribute):
        owner = arg.value.id if isinstance(arg.value, ast.Name) else None
        return arg.attr in _UNIQUE or (owner, arg.attr) in _SCOPED_UNIQUE
    if isinstance(arg, ast.Name):
        return arg.id in _UNIQUE
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return _TEXT_UNIQUE.search(arg.value) is not None
    if isinstance(arg, ast.Call):
        func = arg.func
        if isinstance(func, ast.Attribute) and func.attr in ('random', 'rand'):
            return True  # a deliberately random sample has no order to be stable about
        if isinstance(func, ast.Name) and func.id in ('text', 'literal_column') and arg.args:
            return _is_unique_key(arg.args[0])
    return False


def _totally_ordered(stmt: _Stmt) -> bool:
    return any(
        _is_unique_key(arg) for name, call in stmt.calls if name == 'order_by' for arg in call.args
    )


def _is_probe(stmt: _Stmt) -> bool:
    """``select(1)`` / ``select(literal(..))`` / ``.exists()``: no row is returned to order."""
    if 'exists' in stmt.names():
        return True
    return bool(stmt.root_args) and all(
        isinstance(a, ast.Constant)
        or (
            isinstance(a, ast.Call)
            and (getattr(a.func, 'id', None) or getattr(a.func, 'attr', None))
            in ('literal', 'literal_column', 'true', 'text')
        )
        for a in stmt.root_args
    )


def _is_aggregate(stmt: _Stmt) -> bool:
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == 'func'
        for arg in stmt.root_args
        for n in ast.walk(arg)
    )


@dataclass
class _Walk:
    """Per-module state: ``consumed`` chain calls already described, ``paged`` limits already judged."""

    origins: dict[str, str]
    consumed: set[int] = field(default_factory=set)
    paged: set[int] = field(default_factory=set)
    found: dict[str, list[int]] = field(default_factory=lambda: {r: [] for r in RULES})

    def judge(self, stmt: _Stmt, terminal: str, node_line: int) -> None:
        names = stmt.names()
        page = next((stmt.first(n) for n in ('limit', 'offset', 'fetch') if n in names), None)
        if page is not None and id(page) not in self.paged:
            self.paged.add(id(page))
            if not _totally_ordered(stmt) and not _is_probe(stmt):
                self.found[RULE_PAGE].append(page.lineno)
        if terminal in _ALL and not names & (_BOUND | {'offset'}) and not _is_aggregate(stmt):
            self.found[RULE_READ].append(node_line)


def _walk_scope(node: ast.AST, env: dict[str, _Stmt], walk: _Walk) -> None:
    """Visit ``node`` in source order; each function gets its own copy of the variable map."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
        env = {k: _Stmt(list(v.calls), v.is_stmt, list(v.root_args)) for k, v in env.items()}
    if isinstance(node, ast.Call) and id(node) not in walk.consumed:
        stmt = _describe(node, env, walk.origins)
        if stmt.is_stmt:
            walk.consumed.update(id(call) for _, call in stmt.calls)
            walk.judge(
                stmt, node.func.attr if isinstance(node.func, ast.Attribute) else '', node.lineno
            )
    for child in ast.iter_child_nodes(node):
        _walk_scope(child, env, walk)
        if isinstance(child, ast.Assign | ast.AnnAssign | ast.AugAssign) and child.value:
            _bind(child, env, walk.origins)


def _bind(
    node: ast.Assign | ast.AnnAssign | ast.AugAssign, env: dict[str, _Stmt], origins: dict[str, str]
) -> None:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    assert node.value is not None
    stmt = _describe(node.value, env, origins)
    if not stmt.is_stmt:
        return
    for target in targets:
        if isinstance(target, ast.Name):
            held = env.setdefault(target.id, _Stmt())
            held.merge(stmt)


def _session_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f'{node.value.id}.{node.attr}'
    return None


def _loop_findings(tree: ast.Module, origins: dict[str, str]) -> list[int]:
    """Row queries inside a ``for`` body or a comprehension, found in one pass over the tree."""
    lines: list[int] = []
    stack: list[tuple[ast.AST, bool]] = [(tree, False)]
    while stack:
        node, looped = stack.pop()
        if looped and isinstance(node, ast.Call) and _is_row_query(node, origins):
            lines.append(node.lineno)
        if isinstance(node, ast.For | ast.AsyncFor):
            stack.extend(
                (c, looped or c in (*node.body, *node.orelse)) for c in ast.iter_child_nodes(node)
            )
        elif isinstance(node, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
            elements = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            stack.extend((e, True) for e in elements)
            for index, gen in enumerate(node.generators):
                stack.append((gen.target, looped))
                stack.append((gen.iter, looped or index > 0))
                stack.extend((cond, True) for cond in gen.ifs)
        else:
            stack.extend((c, looped) for c in ast.iter_child_nodes(node))
    return sorted(lines)


def _is_row_query(node: ast.Call, origins: dict[str, str]) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute):
        base = _session_name(func.value)
        if base in _SESSIONS and func.attr in _SESSION_CALLS:
            return func.attr != 'get' or len(node.args) >= 2
    name = _ast_scan.dotted(func, origins)
    return (
        name is not None
        and check_sql_layer._is_layer_dotted(name)
        and bool(node.args)
        and _session_name(node.args[0]) in _SESSIONS
    )


def _may_loop(source: str) -> bool:
    return _LOOP_WORD.search(source) is not None and _MAYBE_LOOP.search(source) is not None


def may_hold_site(source: str) -> bool:
    """Cheap text prefilter; ``count_rules`` of a module it rejects is always empty."""
    return _MAYBE_STATEMENT.search(source) is not None or _may_loop(source)


def count_rules(source: str, rel: str, tree: ast.Module | None = None) -> dict[str, int]:
    """``{rule: sites}`` of one module's source; only the rules that apply to ``rel``."""
    return {rule: len(lines) for rule, lines in locate(source, rel, tree).items()}


def locate(source: str, rel: str, tree: ast.Module | None = None) -> dict[str, list[int]]:
    """``{rule: [line, ...]}`` of one module's source; only the rules that apply to ``rel``."""
    if rel.startswith(SCRIPTS_DIR):
        return {}
    tree = tree or ast.parse(source, filename=rel)
    origins = _ast_scan.import_origins(tree, check_sql_layer._module_name(rel))
    walk = _Walk(origins)
    if _MAYBE_STATEMENT.search(source):
        _walk_scope(tree, {}, walk)
    found = walk.found
    if not rel.startswith(LOOP_EXEMPT) and _may_loop(source):
        found[RULE_LOOP] = _loop_findings(tree, origins)
    return {k: sorted(v) for k, v in found.items() if v}


def _file_counts(job: tuple[str, str]) -> dict[str, int]:
    """``{rule: sites}`` of one ``(root, module)``. Module level, so a pool worker can run it."""
    root, rel = job
    try:
        source = (Path(root) / rel).read_text(encoding='utf-8')
        tree = ast.parse(source, filename=rel)
        return count_rules(source, rel, tree) if may_hold_site(source) else {}
    except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
        msg = f'cannot parse {rel}: {exc}'
        raise _baseline.ScanError(msg) from exc


def scan(root: Path) -> dict[str, int]:
    """Baseline-shaped findings (``path (rule)`` -> sites) for every module under ``backend/app``."""
    if not (root / APP_DIR).is_dir():
        msg = f'{root / APP_DIR} is not a directory'
        raise _baseline.ScanError(msg)
    rels = _ast_scan.python_files(root, APP_DIR)
    per_file = _verdict_cache.cached_map(
        _file_counts,
        [(str(root), rel) for rel in rels],
        name='query-bounds',
        root=root,
        files=[root / rel for rel in rels],
    )
    return {
        f'{rel} ({rule})': n
        for rel, counts in zip(rels, per_file, strict=True)
        for rule, n in counts.items()
    }


def _print_sites(root: Path) -> int:
    """``--sites``: every finding as ``path:line (rule)``, to find what a baseline line stands for."""
    for rel in _ast_scan.python_files(root, APP_DIR):
        source = (root / rel).read_text(encoding='utf-8')
        if not may_hold_site(source):
            continue
        for rule, lines in locate(source, rel).items():
            for line in lines:
                print(f'{rel}:{line} ({rule})')
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the ratchet; exit 0 clean, 1 on a finding, 2 on an unusable scan."""
    if argv is not None and argv[:1] == ['--sites']:
        return _print_sites(Path(argv[1]) if len(argv) > 1 else Path.cwd())
    if argv is None and sys.argv[1:2] == ['--sites']:
        return _print_sites(Path(sys.argv[2]) if len(sys.argv) > 2 else Path.cwd())
    code: int = _baseline.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=Path(__file__).resolve(),
        marker=APP_DIR,
        baseline_name='query_bounds.txt',
        allowlist_name='query_bounds.txt',
        scan=scan,
        unit='site(s)',
        heading=(
            'A page with no total order, a read with no bound, or a query per row. Order on a '
            'unique key last (id), page by keyset, bound the read, fetch once with IN / '
            'selectinload. Never add a line to baselines/query_bounds.txt to hide a new site:'
        ),
        ok_message=lambda f: f'query bounds: ok ({len(f)} baselined file-rule pairs)',
    )
    return code


if __name__ == '__main__':
    sys.exit(main())
