"""Every test that executes schema DDL must be isolated from the other xdist workers.

Postgres takes an ``ACCESS EXCLUSIVE`` lock for ``ALTER TABLE`` / ``DROP TABLE``, and that
lock is not confined to the table named in the statement — dropping a foreign key also
locks the *referenced* table. Under ``-n auto`` nearly every other worker is inserting
``user`` rows at the same moment, so unisolated DDL deadlocks against unrelated tests
(issue #389).

``tests/conftest.py``'s ``db_session`` gives that isolation: ordinary tests take a DB-wide
advisory lock in SHARED mode, and a ``@pytest.mark.ddl_exclusive`` test takes it EXCLUSIVE.
The mechanism only works if the marker is actually applied, and only for connections that
come from ``db_session`` — which is exactly what this module enforces.

It also enforces the *converse*, because the marker is expensive: an EXCLUSIVE acquisition
drains every other worker, so a suite that applies ``ddl_exclusive`` at module scope to
tests that merely *read* the schema turns each of them into a full-suite barrier. That is
what made ``migration_ddl`` 414 s of a 511 s wall clock.

Whether a test runs DDL is decided by *where its SQL comes from*, and the sources are not
interchangeable: a literal in the test, a module-level constant in the test, a constant read
off an ``alembic/versions`` revision (``conn.execute(text(module.UPGRADE_SQL))`` — the shape
this scanner was blind to, which left v381's double replay of ``ALTER TABLE "user"``
unmarked), and a call to a revision's own ``upgrade()``/``downgrade()``.
``test_ddl_marker_discipline_selftest.py`` holds a must-fire and a must-stay-clean case for
each: a detector that silently matches nothing is indistinguishable from a clean suite.

DDL on ``ddl_session`` / ``ddl_engine`` (``fixtures/db_template.py``) or ``seed_session``
(``fixtures/seed_cache.py``) runs in the module's own clone database, where it locks nothing
any other worker uses, so it needs no marker, and a marker on it is the same pointless drain as
one on a read: that is the fourth finding.
"""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Callable
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

_TESTS_ROOT = Path(__file__).resolve().parents[1]

#: The revision files a migration-consistency suite replays. Their ``*_SQL`` constants are
#: the DDL those suites execute, so the scanner has to read them to see it at all.
_VERSIONS_DIR = _TESTS_ROOT.parent / "alembic" / "versions"

#: Statements that take ACCESS EXCLUSIVE. ``CREATE INDEX`` (without CONCURRENTLY, UNIQUE or
#: not) and ``TRUNCATE`` are included because they block DML on the target just as hard.
_DDL = re.compile(
    r"\b(ALTER\s+TABLE|DROP\s+TABLE|CREATE\s+TABLE|TRUNCATE|CREATE\s+(UNIQUE\s+)?INDEX"
    r"|DROP\s+INDEX|(CREATE\s+(OR\s+REPLACE\s+)?|DROP\s+)TRIGGER)\b",
    re.IGNORECASE,
)

#: ``CREATE TEMP TABLE`` puts the table in a session-private ``pg_temp_*`` schema, so DDL on
#: it is invisible to every other connection and needs no isolation at all. Flagging it would
#: be a false finding — and "fixing" a false finding by taking a suite-wide EXCLUSIVE lock
#: would slow the suite to protect nothing.
_TEMP_TABLE = re.compile(r"\bCREATE\s+(GLOBAL\s+|LOCAL\s+)?TEMP(ORARY)?\s+TABLE\b", re.IGNORECASE)

#: A test that opens its own connection can still be protected — by taking the same lock
#: explicitly. ``tests/fixtures/db_locks.py`` exposes the helpers; naming one is the opt-in.
_EXPLICIT_LOCK_HELPERS = frozenset({"acquire_ddl_lock_exclusive"})

#: Calling a revision's own entry point runs every statement in it. ``module.downgrade()``
#: (``test_v386_migration_consistency.py``) and ``command.upgrade(config, "head")`` execute
#: real DDL with no SQL string anywhere in the test file, so the string-based rules below
#: cannot see them.
_MIGRATION_ENTRYPOINTS = frozenset({"upgrade", "downgrade"})

#: File-level pre-filter companion to ``_DDL``: a module whose DDL arrives entirely through
#: a revision entry point contains no DDL keyword of its own.
_MIGRATION_CALL = re.compile(r"\.(upgrade|downgrade)\s*\(")

#: ``REVISION = "v381_approval_state"`` — the revision a consistency suite replays, and so
#: the file its ``*_SQL`` attributes resolve against.
_REVISION_ID = re.compile(r"^v\d+_[a-z0-9_]+$")

#: Tests that execute DDL with no isolation at all, and the reason it is accepted. Empty is
#: the correct state: an entry here says "I accept a deadlock that can wedge the suite".
#: It is deliberately NOT a place to park work — prefer routing through ``db_session`` or
#: calling a ``tests/fixtures/db_locks.py`` helper.
_UNPROTECTED_ALLOWLIST: dict[str, str] = {}


def _iter_test_modules() -> list[Path]:
    """Every module pytest would collect, excluding the separate e2e rootdir."""
    return sorted(p for p in _TESTS_ROOT.rglob("*.py") if "e2e" not in p.parts)


def _module_marker_names(tree: ast.Module | ast.ClassDef) -> set[str]:
    """Marker names applied to a whole module, or class body, via ``pytestmark``."""
    names: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            continue
        for marker in ast.walk(node.value):
            if isinstance(marker, ast.Attribute):
                names.add(marker.attr)
    return names


def _class_marker_names(cls: ast.ClassDef) -> set[str]:
    """Marker names a class applies to every test in it: its decorators and its ``pytestmark``."""
    names = _module_marker_names(cls)
    for dec in cls.decorator_list:
        names |= {n.attr for n in ast.walk(dec) if isinstance(n, ast.Attribute)}
    return names


def _decorator_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names: set[str] = set()
    for dec in fn.decorator_list:
        for node in ast.walk(dec):
            if isinstance(node, ast.Attribute):
                names.add(node.attr)
    return names


def _ddl_constants(tree: ast.Module) -> set[str]:
    """Module-level names bound to a string containing DDL (e.g. ``_GUARD_SQL``)."""
    found: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Constant):
            continue
        if not isinstance(node.value.value, str) or not _DDL.search(node.value.value):
            continue
        found.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return found


def _resolve_string(node: ast.AST, known: dict[str, str]) -> str | None:
    """Best-effort static value of a string expression in a revision module.

    Covers the three shapes the revisions actually use: a literal, an f-string, and
    ``CONSTRAINT_SQL = _CONSTRAINT_TEMPLATE.format(statuses=…)`` (v381) — a ``.format``
    call whose *template* carries the ``ALTER TABLE … ADD CONSTRAINT``. Missing the last
    one would leave ``module.CONSTRAINT_SQL`` invisible even after the attribute lookup
    below was fixed.
    """
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _resolve_string(node.left, known)
        right = _resolve_string(node.right, known)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == "format":
            return _resolve_string(node.func.value, known)
        return None
    if isinstance(node, ast.Name):
        return known.get(node.id)
    return None


def _returned_strings(fn: ast.FunctionDef, known: dict[str, str]) -> list[str]:
    """Static text of every string a module-level function returns (literal / f-string)."""
    out: list[str] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Return) and node.value is not None:
            resolved = _resolve_string(node.value, known)
            if resolved is not None:
                out.append(resolved)
    return out


@functools.cache
def _revision_ddl_constants(revision: str) -> frozenset[str]:
    """Names in one ``alembic/versions`` revision through which a test replays DDL.

    Three shapes: a ``*_SQL`` constant whose value is DDL; a module-level *builder*
    function that returns DDL (``def build_upgrade_sql(lock_timeout) -> str``, v448 — it
    takes a parameter so a test can shorten a timeout); and a ``*_SQL`` constant bound to a
    call of such a builder (``UPGRADE_SQL = build_upgrade_sql()``). The last two were
    invisible: ``_resolve_string`` cannot follow a call, so v448's lock tests executed
    ``CREATE UNIQUE INDEX`` unmarked-looking and were reported as read-only.
    """
    path = _VERSIONS_DIR / f"{revision}.py"
    if not path.exists():
        return frozenset()
    body = ast.parse(path.read_text()).body
    values: dict[str, str] = {}
    ddl: set[str] = set()

    def is_ddl(text: str) -> bool:
        return bool(_DDL.search(text)) and not _TEMP_TABLE.search(text)

    for node in body:
        if isinstance(node, ast.FunctionDef) and any(
            is_ddl(text) for text in _returned_strings(node, values)
        ):
            ddl.add(node.name)
    for node in body:
        if not isinstance(node, ast.Assign):
            continue
        # Anywhere in the expression, not just at its root: v457 builds
        # ``UPGRADE_SQL = "".join(_row_and_truncate(...) for ...)`` (root: ``join``) and v453
        # ``FUNCTIONS_SQL + PRUNE_SQL + _trigger_sql()`` (root: ``+``). A reference to a name
        # already known to hold DDL, or a call of a builder that returns it, makes the whole a DDL.
        builder_call = any(
            (
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Name)
                and inner.func.id in ddl
            )
            or (isinstance(inner, ast.Name) and inner.id in ddl)
            for inner in ast.walk(node.value)
        ) or any(
            is_ddl(_resolve_string(inner, values) or "")
            for inner in ast.walk(node.value)
            if isinstance(inner, ast.Constant | ast.JoinedStr)
        )
        resolved = _resolve_string(node.value, values)
        for target in node.targets:
            if not isinstance(target, ast.Name):
                continue
            if resolved is not None:
                values[target.id] = resolved
            if target.id.endswith("_SQL") and (
                builder_call or (resolved is not None and is_ddl(resolved))
            ):
                ddl.add(target.id)
    return frozenset(ddl)


@functools.cache
def _any_revision_ddl_constants() -> frozenset[str]:
    """The union across every revision — the fallback for a suite that names none."""
    names: set[str] = set()
    for path in sorted(_VERSIONS_DIR.glob("v*.py")):
        names |= _revision_ddl_constants(path.stem)
    return frozenset(names)


def _ddl_attributes(tree: ast.Module) -> frozenset[str]:
    """``*_SQL`` attribute names that hold DDL, e.g. ``module.UPGRADE_SQL``.

    A consistency suite loads its revision by path and replays a constant from it, so the
    SQL is nowhere in the test file. Resolution prefers the module-level ``REVISION``
    constant, which is exact; a suite that names no revision falls back to the union over
    all revisions, because guessing wrong in *that* direction only costs a marker,
    while missing the DDL costs a wedged suite.
    """
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "REVISION" for t in node.targets):
            continue
        value = _resolve_string(node.value, {})
        if value is not None and _REVISION_ID.match(value):
            return _revision_ddl_constants(value)
    return _any_revision_ddl_constants()


_CREATE_DATABASE = re.compile(r"^\s*CREATE\s+DATABASE\b", re.IGNORECASE)


#: Shared helper modules under ``tests/unit`` whose functions may hand a test a database of its own.
_SHARED_SCRATCH_MODULES = ("_migration_detection", "_migration_scratch")


def _created_database_names(fn: ast.AST) -> set[str]:
    """Names ``fn`` interpolates into a ``CREATE DATABASE "{name}"`` f-string."""
    created: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.JoinedStr):
            head = node.values[0] if node.values else None
            if (
                isinstance(head, ast.Constant)
                and isinstance(head.value, str)
                and _CREATE_DATABASE.match(head.value)
            ):
                created |= {
                    v.value.id
                    for v in node.values
                    if isinstance(v, ast.FormattedValue) and isinstance(v.value, ast.Name)
                }
    return created


@functools.cache
def _shared_openers(module: str) -> frozenset[str]:
    """Functions of the shared helper ``tests/unit/support/<module>.py`` that create a database of their own.

    Read from the helper's own source, so a name is trusted only while its body really runs
    ``CREATE DATABASE`` (``scratch_connection``, ``scratch_database``)."""
    path = _TESTS_ROOT / "unit" / "support" / f"{module}.py"
    return _local_openers(ast.parse(path.read_text(encoding="utf-8")), frozenset())


def _imported_shared_openers(tree: ast.Module) -> frozenset[str]:
    """Shared opener names ``tree`` imports from a ``_SHARED_SCRATCH_MODULES`` helper, as bound.

    Imports inside a test body count too: many migration tests import the helper locally."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        module = node.module.rsplit(".", 1)[-1]
        if module not in _SHARED_SCRATCH_MODULES:
            continue
        shared = _shared_openers(module)
        names |= {alias.asname or alias.name for alias in node.names if alias.name in shared}
    return frozenset(names)


def _private_database_openers(tree: ast.Module) -> frozenset[str]:
    """Names of helpers that hand a test a database they created: a shared helper's opener the
    module imports (``scratch_connection``, ``scratch_database``), every module-level function that
    runs ``CREATE DATABASE`` on a name it makes up, and every module-level function that opens one
    of those in a ``with`` and hands its connection on."""
    return _local_openers(tree, _imported_shared_openers(tree))


def _local_openers(tree: ast.Module, imported: frozenset[str]) -> frozenset[str]:
    """``imported`` plus the module-level functions of ``tree`` that open a private database."""
    functions = [
        node for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    openers = set(imported) | {fn.name for fn in functions if _created_database_names(fn)}
    grew = True
    while grew:
        grew = False
        for fn in functions:
            if fn.name in openers:
                continue
            if any(
                isinstance(item.context_expr, ast.Call)
                and isinstance(item.context_expr.func, ast.Name)
                and item.context_expr.func.id in openers
                for node in ast.walk(fn)
                if isinstance(node, ast.With | ast.AsyncWith)
                for item in node.items
            ):
                openers.add(fn.name)
                grew = True
    return frozenset(openers)


def _bound_names(target: ast.AST | None) -> set[str]:
    """Names an ``as`` target binds: ``as conn`` or ``as (engine, url)``."""
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Tuple | ast.List):
        return {n for elt in target.elts for n in _bound_names(elt)}
    return set()


def _rooted_in(expr: ast.AST, private: set[str]) -> bool:
    """True when ``expr`` is a private engine or connection, or is made from one.

    ``scratch``; ``scratch.begin()``; ``scratch.connect().execution_options(...)``; and a helper
    handed one, ``_autocommit(scratch)``. Anything else (a call on the shared engine, an
    unrelated context manager) is not.
    """
    if isinstance(expr, ast.Name):
        return expr.id in private
    if not isinstance(expr, ast.Call):
        return False
    if isinstance(expr.func, ast.Attribute) and _rooted_in(expr.func.value, private):
        return True
    return any(_rooted_in(arg, private) for arg in expr.args)


def _calls_on_a_private_database(fn: ast.AST, openers: frozenset[str] = frozenset()) -> set[int]:
    """``id()`` of the calls ``fn`` runs on a Postgres database it created itself.

    A database the function makes (``CREATE DATABASE "{name}"``) is invisible to every other
    worker until the function hands it out, so DDL on it takes no lock anybody else waits on,
    for the same reason a ``CREATE TEMP TABLE`` does not. Only the narrow, provable shape
    counts: an engine built with ``database=<that name>``, and an ``.execute`` on a connection
    taken from it by a ``with`` (``.begin()``, ``.connect()``, or a helper handed the engine),
    inside that ``with``. Anything else on another connection (even one reusing the name
    ``conn``) is still DDL.

    ``openers`` names helpers that create such a database and hand it out
    (``_private_database_openers``): inside ``with opener(...) as scratch:`` the bound names are
    the helper's own engine or connection, so they count like an engine built here. A revision's
    ``upgrade()`` / ``downgrade()`` called under a migration context configured on one of these
    connections runs on it too.
    """
    created = _created_database_names(fn)
    private_names: set[str] = set()
    private: set[int] = set()

    def calls_in(body: list[ast.stmt], keep: Callable[[ast.Call], bool]) -> set[int]:
        return {
            id(call)
            for stmt in body
            for call in ast.walk(stmt)
            if isinstance(call, ast.Call) and keep(call)
        }

    def executes_on(receivers: set[str]) -> Callable[[ast.Call], bool]:
        return lambda call: (
            isinstance(call.func, ast.Attribute)
            and call.func.attr == "execute"
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id in receivers
        )

    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if (
                getattr(node.value.func, "id", getattr(node.value.func, "attr", ""))
                != "create_engine"
            ):
                continue
            if any(
                isinstance(kw, ast.keyword)
                and kw.arg == "database"
                and isinstance(kw.value, ast.Name)
                and kw.value.id in created
                for kw in ast.walk(node.value)
            ):
                private_names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    withs = [n for n in ast.walk(fn) if isinstance(n, ast.With | ast.AsyncWith)]
    for _ in range(3):  # a name bound from a name bound earlier
        for node in withs:
            for item in node.items:
                opened = item.context_expr
                from_opener = (
                    isinstance(opened, ast.Call)
                    and isinstance(opened.func, ast.Name)
                    and opened.func.id in openers
                )
                if not (from_opener or _rooted_in(opened, private_names)):
                    continue
                bound = _bound_names(item.optional_vars)
                private_names |= bound
                private |= calls_in(node.body, executes_on(bound))
    # ``with scratch.begin() as conn, Operations.context(MigrationContext.configure(connection=conn))``
    # and ``with _operations(scratch):``, a helper that installs that context on the engine.
    for node in withs:
        if any(
            (
                isinstance(kw, ast.keyword)
                and kw.arg == "connection"
                and isinstance(kw.value, ast.Name)
                and kw.value.id in private_names
            )
            or (
                isinstance(item.context_expr, ast.Call)
                and isinstance(item.context_expr.func, ast.Name)
                and _rooted_in(item.context_expr, private_names)
            )
            for item in node.items
            for kw in ast.walk(item.context_expr)
        ):
            private |= calls_in(
                node.body,
                lambda call: (
                    isinstance(call.func, ast.Attribute)
                    and call.func.attr in _MIGRATION_ENTRYPOINTS
                ),
            )
    return private


def _is_ddl_call(node: ast.Call, ddl_consts: set[str], ddl_attrs: frozenset[str]) -> bool:
    """True when this one call runs a revision entry point or passes DDL to ``.execute``."""
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in _MIGRATION_ENTRYPOINTS:
        return True
    if not (isinstance(func, ast.Attribute) and func.attr == "execute"):
        return False
    for arg in node.args:
        for inner in ast.walk(arg):
            if isinstance(inner, ast.Constant) and isinstance(inner.value, str):
                if _DDL.search(inner.value) and not _TEMP_TABLE.search(inner.value):
                    return True
            elif isinstance(inner, ast.JoinedStr):
                joined = "".join(
                    v.value
                    for v in inner.values
                    if isinstance(v, ast.Constant) and isinstance(v.value, str)
                )
                if _DDL.search(joined) and not _TEMP_TABLE.search(joined):
                    return True
            # A local constant (``_GUARD_SQL``) or one read off a revision module
            # (``module.UPGRADE_SQL``). Both are already known to hold DDL.
            elif (isinstance(inner, ast.Name) and inner.id in ddl_consts) or (
                isinstance(inner, ast.Attribute) and inner.attr in ddl_attrs
            ):
                return True
    return False


def _executes_ddl(
    fn: ast.AST,
    ddl_consts: set[str],
    ddl_attrs: frozenset[str],
    skip: frozenset[int] | set[int] = frozenset(),
    openers: frozenset[str] = frozenset(),
) -> bool:
    """True when a DDL string is *passed to* ``.execute(...)``, or a revision is replayed.

    The distinction matters. Three suites assert on the migration file's *source text*
    (``assert 'CREATE TABLE IF NOT EXISTS chat_project' in source``) and one passes
    ``"'; DROP TABLE media_file; --"`` as a SQL-injection payload expecting a 422. None of
    those execute anything, and marking them would reintroduce the barrier this guards
    against. By the same token ``module.RENAME_SQL`` (v379) and
    ``module.RETIRED_AUTH_CONFIG_KEYS_SQL`` (v377) are UPDATE/DELETE, so resolving an
    attribute has to read the constant's *value* rather than assume ``_SQL`` means DDL.
    ``skip`` holds the ``id()`` of calls known to run elsewhere (on a test's clone);
    ``openers`` names the module's helpers that hand out a private database.
    """
    private = _calls_on_a_private_database(fn, openers) | set(skip)
    return any(
        isinstance(node, ast.Call)
        and id(node) not in private
        and _is_ddl_call(node, ddl_consts, ddl_attrs)
        for node in ast.walk(fn)
    )


#: Fixtures that hand a test its module's clone database: a copy of the bare template
#: (``fixtures/db_template.py``) or of the module's seed (``fixtures/seed_cache.py``).
_CLONE_SESSIONS = frozenset({"ddl_session", "seed_session"})
_CLONE_FIXTURES = _CLONE_SESSIONS | {"ddl_engine"}


def _params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    return {a.arg for a in fn.args.args} | {a.arg for a in fn.args.kwonlyargs}


def _calls_on_the_clone(fn: ast.AST) -> set[int]:
    """``id()`` of the calls ``fn`` runs on its clone: through ``ddl_session`` or
    ``seed_session``, a connection taken from one (``conn = ddl_session.connection()``), or one
    opened on ``ddl_engine`` (``with ddl_engine.begin() as conn``)."""
    sessions = set(_CLONE_SESSIONS)
    engines = {"ddl_engine"}

    def opens_clone(expr: ast.AST) -> bool:
        if not (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)):
            return False
        owner = expr.func.value
        if not isinstance(owner, ast.Name):
            return False
        return (owner.id in sessions and expr.func.attr == "connection") or (
            owner.id in engines and expr.func.attr in {"connect", "begin"}
        )

    for _ in range(2):  # a name bound from a name bound earlier
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and opens_clone(node.value):
                sessions |= {t.id for t in node.targets if isinstance(t, ast.Name)}
            elif isinstance(node, ast.With | ast.AsyncWith):
                for item in node.items:
                    if opens_clone(item.context_expr) and isinstance(item.optional_vars, ast.Name):
                        sessions.add(item.optional_vars.id)
    return {
        id(node)
        for node in ast.walk(fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and (
            (isinstance(node.func.value, ast.Name) and node.func.value.id in sessions)
            or opens_clone(node.func.value)
        )
    }


def _ddl_targets(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    ddl_consts: set[str],
    ddl_attrs: frozenset[str],
    openers: frozenset[str] = frozenset(),
) -> tuple[bool, bool]:
    """``(runs DDL on the shared database, runs DDL on its clone)`` for one test or fixture.

    A function holding only clone fixtures runs everything on the clone. One holding both
    sorts runs on the clone only the calls ``_calls_on_the_clone`` proves are there; anything
    else, a revision entry point included, counts as the shared database.
    """
    params = _params(fn)
    if not params & _CLONE_FIXTURES:
        return _executes_ddl(fn, ddl_consts, ddl_attrs, openers=openers), False
    if not params & _POSTGRES_FIXTURES:
        return False, _executes_ddl(fn, ddl_consts, ddl_attrs, openers=openers)
    on_clone = _calls_on_the_clone(fn)
    clone = any(
        isinstance(node, ast.Call)
        and id(node) in on_clone
        and _is_ddl_call(node, ddl_consts, ddl_attrs)
        for node in ast.walk(fn)
    )
    return _executes_ddl(fn, ddl_consts, ddl_attrs, skip=on_clone, openers=openers), clone


def _fixture_defs(scope: ast.Module | ast.ClassDef) -> list[ast.FunctionDef]:
    """Fixtures defined directly in a module or class body (a class's are its tests' only)."""
    return [
        node
        for node in scope.body
        if isinstance(node, ast.FunctionDef) and "fixture" in _decorator_names(node)
    ]


def _autouse_fixtures(scope: ast.Module | ast.ClassDef) -> set[str]:
    """Names of the fixtures in ``scope`` that run for every test below it without being asked."""
    return {
        node.name
        for node in _fixture_defs(scope)
        for dec in node.decorator_list
        if isinstance(dec, ast.Call)
        and any(
            kw.arg == "autouse" and isinstance(kw.value, ast.Constant) and kw.value.value is True
            for kw in dec.keywords
        )
    }


def _ddl_fixtures(
    tree: ast.Module | ast.ClassDef,
    ddl_consts: set[str],
    ddl_attrs: frozenset[str],
    openers: frozenset[str] = frozenset(),
) -> set[str]:
    """Fixtures of one scope whose body executes DDL on the shared database.

    A test that requests one runs that DDL on its own connection even though its body shows
    none (v456's ``bare`` dropped the three indexes, then the test replayed the revision).
    """
    return {
        node.name
        for node in _fixture_defs(tree)
        if _ddl_targets(node, ddl_consts, ddl_attrs, openers)[0]
    }


def _clone_ddl_fixtures(
    tree: ast.Module | ast.ClassDef,
    ddl_consts: set[str],
    ddl_attrs: frozenset[str],
    openers: frozenset[str] = frozenset(),
) -> set[str]:
    """Fixtures of one scope whose body executes DDL on the test's clone (``ddl_session``)."""
    return {
        node.name
        for node in _fixture_defs(tree)
        if _ddl_targets(node, ddl_consts, ddl_attrs, openers)[1]
    }


#: Fixtures that hand a test a connection to the shared Postgres.
_POSTGRES_FIXTURES = frozenset({"db_session", "client"})


def _only_private_sqlite(tree: ast.Module) -> bool:
    """True when the module's only database is an SQLite engine it builds itself.

    ``create_engine("sqlite://")`` is a private in-memory database (a file URL is a private
    file): its DDL locks nothing any other worker can see, for the same reason a
    ``CREATE TEMP TABLE`` does not. The exemption holds only when every engine the module
    builds is SQLite, it imports nothing from ``app.db`` and no function takes a Postgres
    fixture, so a module that also reaches the shared database is still scanned.
    """
    engines = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("app.db"):
            return False
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            params = {a.arg for a in node.args.args} | {a.arg for a in node.args.kwonlyargs}
            if params & _POSTGRES_FIXTURES:
                return False
        if not isinstance(node, ast.Call):
            continue
        name = (
            node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        )
        if name != "create_engine":
            continue
        url = node.args[0] if node.args else None
        if not (
            isinstance(url, ast.Constant)
            and isinstance(url.value, str)
            and url.value.startswith("sqlite:")
        ):
            return False
        engines += 1
    return engines > 0


def _takes_lock_explicitly(fn: ast.AST) -> bool:
    """True when the test calls a ``tests/fixtures/db_locks.py`` helper itself."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            name = (
                node.func.attr
                if isinstance(node.func, ast.Attribute)
                else getattr(node.func, "id", "")
            )
            if name in _EXPLICIT_LOCK_HELPERS:
                return True
    return False


def _uses_db_session(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True when the test takes the ``db_session`` fixture (directly or via ``client``)."""
    params = {a.arg for a in fn.args.args} | {a.arg for a in fn.args.kwonlyargs}
    return bool(params & {"db_session", "client"})


class Findings(NamedTuple):
    unmarked: list[str]
    unprotected: list[str]
    over_marked: list[str]
    marked_in_clone: list[str]


def _tests_with_scopes(
    node: ast.AST, chain: tuple[ast.Module | ast.ClassDef, ...] = ()
) -> Iterator[tuple[ast.FunctionDef | ast.AsyncFunctionDef, tuple[ast.Module | ast.ClassDef, ...]]]:
    """Every ``test_*`` function with the module and classes enclosing it, outermost first.

    Descends through ``if``/``try``/``with`` blocks and into classes; a function body holds no
    tests pytest would collect.
    """
    if isinstance(node, ast.Module | ast.ClassDef):
        chain = (*chain, node)
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            if child.name.startswith("test_"):
                yield child, chain
        else:
            yield from _tests_with_scopes(child, chain)


def _classify(tree: ast.Module, rel: str) -> Findings:
    """The findings for one parsed test module (``rel`` prefixes each test id).

    A test sees the markers of every class around it, and the fixtures of its module and of
    those classes. An autouse fixture counts as requested by every test in its scope: its DDL
    runs on that test's connection though the test names nothing.
    """
    found = Findings([], [], [], [])
    ddl_consts = _ddl_constants(tree)
    ddl_attrs = _ddl_attributes(tree)
    private_sqlite = _only_private_sqlite(tree)
    openers = _private_database_openers(tree)

    for node, chain in _tests_with_scopes(tree):
        classes = [s for s in chain if isinstance(s, ast.ClassDef)]
        markers = _module_marker_names(tree) | _decorator_names(node)
        for cls in classes:
            markers |= _class_marker_names(cls)
        shared_fixtures: set[str] = set()
        clone_fixtures: set[str] = set()
        autouse: set[str] = set()
        for scope in chain:
            shared_fixtures |= _ddl_fixtures(scope, ddl_consts, ddl_attrs, openers)
            clone_fixtures |= _clone_ddl_fixtures(scope, ddl_consts, ddl_attrs, openers)
            autouse |= _autouse_fixtures(scope)

        ident = f"{rel}::{node.name}"
        marked = "ddl_exclusive" in markers
        requested = _params(node) | autouse
        on_shared, on_clone = _ddl_targets(node, ddl_consts, ddl_attrs, openers)
        runs_ddl = not private_sqlite and (on_shared or bool(requested & shared_fixtures))
        in_clone = on_clone or bool(requested & clone_fixtures)

        if not runs_ddl:
            if marked:
                (found.marked_in_clone if in_clone else found.over_marked).append(ident)
        elif _takes_lock_explicitly(node):
            pass  # opted in by hand — the strongest form of protection available
        elif not _uses_db_session(node):
            if ident not in _UNPROTECTED_ALLOWLIST:
                found.unprotected.append(ident)
        elif not marked:
            found.unmarked.append(ident)
    return found


@functools.cache
def _collect() -> Findings:
    """Every finding across the test tree."""
    found = Findings([], [], [], [])
    for path in _iter_test_modules():
        source = path.read_text()
        if not (_DDL.search(source) or _MIGRATION_CALL.search(source)):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:  # a syntax error fails collection anyway
            continue
        one = _classify(tree, path.relative_to(_TESTS_ROOT).as_posix())
        for total, part in zip(found, one, strict=True):
            total.extend(part)
    return found


def test_every_ddl_test_carries_the_marker() -> None:
    """DDL through ``db_session`` without ``ddl_exclusive`` can deadlock any worker."""
    assert not _collect()[0], (
        "These tests execute schema DDL through db_session but do not carry "
        "@pytest.mark.ddl_exclusive, so nothing stops them running beside another "
        "worker's INSERT on the same table (issue #389):\n  " + "\n  ".join(_collect()[0])
    )


def test_no_ddl_runs_outside_the_advisory_lock() -> None:
    """DDL on a self-opened connection cannot be protected by the marker at all."""
    assert not _collect()[1], (
        "These tests execute schema DDL on a connection that does not come from "
        "db_session, so the advisory lock never covers them. Either route them through "
        "db_session or take the lock explicitly and add an allowlist entry:\n  "
        + "\n  ".join(_collect()[1])
    )


def test_the_marker_is_not_applied_to_tests_that_only_read() -> None:
    """Each EXCLUSIVE acquisition drains every other worker — do not spend it on a read.

    This is the regression guard for the 414 s ``migration_ddl`` critical path: applying
    ``ddl_exclusive`` at module scope turns every read-only schema assertion in the module
    into a full-suite barrier.
    """
    assert not _collect()[2], (
        "These tests carry ddl_exclusive but never execute DDL. Each one is a "
        "stop-the-world barrier for no reason — move the marker onto the specific tests "
        "that run ALTER/DROP/CREATE:\n  " + "\n  ".join(_collect()[2])
    )


def test_ddl_in_a_clone_does_not_carry_the_marker() -> None:
    """A test on ``ddl_session`` runs its DDL in its own database: the marker would only drain
    every other worker, which is what moving the test into a clone removed."""
    assert not _collect().marked_in_clone, (
        "These tests run their DDL on ddl_session/ddl_engine (their module's clone database) "
        "but still carry ddl_exclusive, a stop-the-world barrier that protects nothing "
        "there. Remove the marker:\n  " + "\n  ".join(_collect().marked_in_clone)
    )


def test_the_unprotected_allowlist_is_honest() -> None:
    """A stale allowlist grants an exemption to nothing while reading as deliberate.

    Written as one test rather than a ``parametrize`` over the allowlist so that the empty
    case — the correct one — passes instead of reporting a permanent skip.
    """
    stale: list[str] = []
    unexplained: list[str] = []
    for ident, reason in sorted(_UNPROTECTED_ALLOWLIST.items()):
        rel, _, name = ident.partition("::")
        path = _TESTS_ROOT / rel
        if not path.exists() or f"def {name}(" not in path.read_text():
            stale.append(ident)
        if not reason.strip():
            unexplained.append(ident)

    assert not stale, f"allowlist entries point at tests that no longer exist: {stale}"
    assert not unexplained, f"allowlist entries need a written reason: {unexplained}"
