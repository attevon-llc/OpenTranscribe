#!/usr/bin/env python3
"""SQL-layer ratchet: statements, execution and connections live in the repository layer.

Six rules, read with ``ast`` (a name is resolved through the module's imports, so
``PIL.ImageDraw.text`` is not ``sqlalchemy.text``). Baseline key: ``path (rule)``.

1. ``orm_query``: ``<x>.query(...)`` and ``<x>.get(Model, ...)`` with an ``app.models`` class,
   in a module that imports sqlalchemy, a DB driver or ``app.db``.
2. ``core_builder``: ``sqlalchemy.select``, ``insert``, ``update``, ``delete`` (also from
   ``sqlalchemy.dialects.postgresql``).
3. ``text``: ``sqlalchemy.text`` and any ``.exec_driver_sql(``.
4. ``execute``: ``.execute(``, ``.scalars(``, ``.scalar(`` or ``.stream(`` with an argument, in a
   module that imports sqlalchemy, a driver or ``app.db``, unless the first argument is a call
   into a repository module (a service passing its session to a repository is legal).
5. ``connection``: ``create_engine``, ``create_async_engine``, a driver ``connect`` or pool and
   ``.driver_connection`` anywhere but ``app/db/base.py``, ``migration_connection.py``,
   ``migrations.py`` and ``probe_engine.py``.
6. ``offset``: ``OFFSET`` in a statement or ``.offset(`` of a builder, other than the
   ``OFFSET 0`` planner fence, anywhere under ``backend/app``: page by keyset.

The repository layer is ``backend/app/db/``, every ``*_queries.py``, ``*_query.py``,
``queries.py`` and ``repository.py`` module and every ``repository/`` package. Rules 1-4 do not
apply inside it; ``backend/app/models/`` is exempt from rule 3 only (``server_default=text(..)``).
Rules 5 and 6 apply everywhere. A site leaves the baseline by moving its statement into such a
module, never by renaming a file without moving its SQL. Alembic and ``backend/tests`` are out
of scope.

Usage:
    check_sql_layer.py [--root DIR] [--baseline FILE] [--tighten]
    check_sql_layer.py --write-baseline --reason TEXT [--force]

Adapted from OpenProcessor ``scripts/codegen/check_sql_layer.py`` (ef545e9473).
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _ast_scan
import _baseline
import _verdict_cache

APP_DIR = 'backend/app'
DB_LAYER = 'backend/app/db/'
MODELS_DIR = 'backend/app/models/'
ENGINE_MODULES = frozenset(
    {
        'backend/app/db/base.py',
        'backend/app/db/migration_connection.py',
        'backend/app/db/migrations.py',
        'backend/app/db/probe_engine.py',
    }
)

RULE_ORM = 'orm_query'
RULE_BUILDER = 'core_builder'
RULE_TEXT = 'text'
RULE_EXECUTE = 'execute'
RULE_CONNECTION = 'connection'
RULE_OFFSET = 'offset'
RULES = (RULE_ORM, RULE_BUILDER, RULE_TEXT, RULE_EXECUTE, RULE_CONNECTION, RULE_OFFSET)

_EXECUTE_ATTRS = frozenset({'execute', 'scalars', 'scalar', 'stream'})
_DB_MODULES = ('sqlalchemy', 'psycopg', 'psycopg2', 'asyncpg', 'app.db')
_BUILDERS = frozenset({'select', 'insert', 'update', 'delete'})
_CONNECTIONS = frozenset(
    {
        'sqlalchemy.create_engine',
        'sqlalchemy.ext.asyncio.create_async_engine',
        'psycopg.connect',
        'psycopg.Connection.connect',
        'psycopg.AsyncConnection.connect',
        'psycopg2.connect',
        'psycopg2.pool.SimpleConnectionPool',
        'psycopg2.pool.ThreadedConnectionPool',
        'asyncpg.connect',
        'asyncpg.create_pool',
    }
)
# ``OFFSET :x``, ``OFFSET %s``, ``OFFSET $1``, ``OFFSET {n}``, ``OFFSET 20``; never ``OFFSET 0``.
_OFFSET = re.compile(r'\bOFFSET\s+(?:(?!0\b)\d+|[:$%{])', re.IGNORECASE)
# Lower-case "offset 5 chars" is prose unless the string also reads as SQL.
_SQL_CONTEXT = re.compile(r'\b(?:select|from|where|limit|order\s+by|returning)\b', re.IGNORECASE)


# Text prefilter: a module that does not match is never walked. A site needs either ``offset`` (rule 6,
# in a string or a ``.offset(`` call) or ``driver_connection``, or both of
#   * a database origin: ``sqlalchemy`` / a driver / ``app.db`` (an import names it; a relative one
#     ends in ``db``), and
#   * a call of one of the names the rules look at, or an ``import ... as`` alias of one.
# ``test_guard_sql_layer.py`` plants every site kind and checks the whole tree agrees.
_OFFSET_OR_DRIVER = re.compile(r'offset|driver_connection', re.IGNORECASE)
_DB_ORIGIN = re.compile(r'sqlalchemy|psycopg|asyncpg|\bdb\b', re.IGNORECASE)
_SITE_CALL = re.compile(
    r'\b(?:query|get|execute|scalars|scalar|stream|select|insert|update|delete|text'
    r'|exec_driver_sql|create_engine|create_async_engine|connect|SimpleConnectionPool'
    r'|ThreadedConnectionPool|create_pool)\b\s*(?:\(|as\b)',
    re.IGNORECASE,
)


def may_hold_site(source: str) -> bool:
    """Cheap text prefilter; ``count_rules`` of a module it rejects is always empty."""
    return _OFFSET_OR_DRIVER.search(source) is not None or (
        _DB_ORIGIN.search(source) is not None and _SITE_CALL.search(source) is not None
    )


def in_repository_layer(rel: str) -> bool:
    """True for ``app/db`` and for query/repository modules (rules 1-4 do not apply there)."""
    if rel.startswith(DB_LAYER):
        return True
    parts = rel.split('/')
    name = parts[-1]
    return (
        name in ('queries.py', 'repository.py')
        or name.endswith(('_queries.py', '_query.py'))
        or 'repository' in parts[:-1]
    )


def _module_name(rel: str) -> str:
    return rel.removeprefix('backend/').removesuffix('.py').replace('/', '.')


def _is_layer_dotted(name: str) -> bool:
    parts = name.split('.')
    if name == 'app.db' or name.startswith('app.db.'):
        return True
    return any(
        p in ('queries', 'repository') or p.endswith(('_queries', '_query')) for p in parts[:-1]
    )


def _is_zero(arg: ast.expr) -> bool:
    """The ``OFFSET 0`` fence: the constant ``0`` or ``literal_column('0')``."""
    if isinstance(arg, ast.Call) and len(arg.args) == 1 and not arg.keywords:
        arg = arg.args[0]
    return isinstance(arg, ast.Constant) and arg.value in (0, '0')


def _calls_into_layer(arg: ast.expr, origins: dict[str, str]) -> bool:
    if not isinstance(arg, ast.Call):
        return False
    name = _ast_scan.dotted(arg.func, origins)
    return name is not None and _is_layer_dotted(name)


def _offset_sites(text: str) -> int:
    sql = _SQL_CONTEXT.search(text) is not None
    return sum(1 for m in _OFFSET.finditer(text) if sql or m.group(0).startswith('OFFSET'))


def _is_model_get(node: ast.Call, origins: dict[str, str]) -> bool:
    """``session.get(Model, pk)``: the first argument is an ``app.models`` class."""
    if len(node.args) < 2:
        return False
    name = _ast_scan.dotted(node.args[0], origins)
    return name is not None and name.startswith('app.models.')


@dataclass(frozen=True)
class _Context:
    rel: str
    origins: dict[str, str]
    layer: bool
    text_exempt: bool
    touches_db: bool


def count_rules(source: str, rel: str, tree: ast.Module | None = None) -> dict[str, int]:
    """``{rule: sites}`` of one module's source; only the rules that apply to ``rel``."""
    tree = tree or ast.parse(source, filename=rel)
    origins = _ast_scan.import_origins(tree, _module_name(rel))
    layer = in_repository_layer(rel)
    ctx = _Context(
        rel=rel,
        origins=origins,
        layer=layer,
        text_exempt=layer or rel.startswith(MODELS_DIR),
        touches_db=any(
            o == m or o.startswith(f'{m}.') for o in origins.values() for m in _DB_MODULES
        ),
    )
    skip = _ast_scan.docstring_ids(tree)
    inside_joined: set[int] = set()
    found = dict.fromkeys(RULES, 0)
    for node in _ast_scan.walk(tree):
        if isinstance(node, ast.JoinedStr):
            # ``walk`` yields parents first: the parts are visited after the f-string that holds them.
            inside_joined.update(id(p) for p in node.values)
        if isinstance(node, ast.Constant | ast.JoinedStr):
            text = _ast_scan.string_text(node)
            if text and id(node) not in skip and id(node) not in inside_joined:
                found[RULE_OFFSET] += _offset_sites(text)
        if (
            isinstance(node, ast.Attribute)
            and node.attr == 'driver_connection'
            and rel not in ENGINE_MODULES
        ):
            found[RULE_CONNECTION] += 1
        if isinstance(node, ast.Call):
            _count_statement_site(node, ctx, found)
    return {k: v for k, v in found.items() if v}


def _is_orm_site(node: ast.Call, attr: str | None, ctx: _Context) -> bool:
    if not ctx.touches_db:
        return False
    if attr == 'query':
        return bool(node.args)
    return attr == 'get' and _is_model_get(node, ctx.origins)


def _count_statement_site(node: ast.Call, ctx: _Context, found: dict[str, int]) -> None:
    name = _ast_scan.dotted(node.func, ctx.origins)
    attr = node.func.attr if isinstance(node.func, ast.Attribute) else None
    if attr == 'offset' and not (node.args and _is_zero(node.args[0])):
        found[RULE_OFFSET] += 1
    if ctx.rel not in ENGINE_MODULES and name in _CONNECTIONS:
        found[RULE_CONNECTION] += 1
    is_text = attr == 'exec_driver_sql' or (
        name is not None and name.startswith('sqlalchemy.') and name.endswith('.text')
    )
    if is_text:
        if not ctx.text_exempt:
            found[RULE_TEXT] += 1
        return
    if ctx.layer:
        return
    if name is not None and name.startswith('sqlalchemy.') and name.rsplit('.', 1)[-1] in _BUILDERS:
        found[RULE_BUILDER] += 1
    elif _is_orm_site(node, attr, ctx):
        found[RULE_ORM] += 1
    elif (
        ctx.touches_db
        and attr in _EXECUTE_ATTRS
        and node.args
        and not _calls_into_layer(node.args[0], ctx.origins)
    ):
        found[RULE_EXECUTE] += 1


def _file_counts(job: tuple[str, str]) -> dict[str, int]:
    """``{rule: sites}`` of one ``(root, module)``. Module level, so a pool worker can run it."""
    root, rel = job
    try:
        source = (Path(root) / rel).read_text(encoding='utf-8')
        # Every module is parsed (an unparseable one must fail the scan); only those that can
        # hold a site are walked.
        tree = ast.parse(source, filename=rel)
        return count_rules(source, rel, tree) if may_hold_site(source) else {}
    except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
        msg = f'cannot parse {rel}: {exc}'
        raise _baseline.ScanError(msg) from exc


def scan(root: Path) -> dict[str, int]:
    """Baseline-shaped findings (``path (rule)`` -> sites) for every module under ``backend/app``."""
    app = root / APP_DIR
    if not app.is_dir():
        msg = f'{app} is not a directory'
        raise _baseline.ScanError(msg)
    rels = _ast_scan.python_files(root, APP_DIR)
    per_file = _verdict_cache.cached_map(
        _file_counts,
        [(str(root), rel) for rel in rels],
        name='sql-layer',
        root=root,
        files=[root / rel for rel in rels],
    )
    return {
        f'{rel} ({rule})': n
        for rel, counts in zip(rels, per_file, strict=True)
        for rule, n in counts.items()
    }


def main(argv: list[str] | None = None) -> int:
    """Run the ratchet; exit 0 clean, 1 on a finding, 2 on an unusable scan."""
    code: int = _baseline.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=Path(__file__).resolve(),
        marker=APP_DIR,
        baseline_name='sql_layer.txt',
        allowlist_name='sql_layer.txt',
        scan=scan,
        unit='site(s)',
        heading=(
            'SQL, statement execution or a connection outside the repository layer, or an '
            'OFFSET page. Put the statement in a *_queries.py / repository module and call '
            'it; open connections only through app/db; page by keyset. Never add a line to '
            'baselines/sql_layer.txt to hide a new site:'
        ),
        ok_message=lambda f: f'sql layer: ok ({len(f)} baselined file-rule pairs)',
    )
    return code


if __name__ == '__main__':
    sys.exit(main())
