"""A migrated template database, and a per-module clone of it for tests that run schema DDL.

DDL on the shared test database takes ``ACCESS EXCLUSIVE`` locks that can deadlock any other
worker, so such a test used to carry ``ddl_exclusive``, which drains every worker
(``notes/ddl-isolation-lock.md``). DDL in another database takes no lock in the shared one, so a
test on ``ddl_session`` runs in its module's own copy and needs no marker at all.

- **Template** ``ot_tpl_<key16>``: built once per schema by the production migrate step
  (``python -m app.startup.migrate``), so it has the post-upgrade concurrent indexes and the role
  reconcile that bare ``alembic upgrade head`` skips. Then ``IS_TEMPLATE true ALLOW_CONNECTIONS
  false``: "no other sessions can be connected to the template database while it is being
  copied" (PostgreSQL 17, CREATE DATABASE, Notes), so nothing ever connects to it again.
- **Clone** ``ot_t_<worker>_<pid>_<n>_<hex8>``: ``CREATE DATABASE ... TEMPLATE ... STRATEGY ...``
  per module per xdist worker, dropped ``WITH (FORCE)`` in a ``finally``. The strategy follows the
  template's size (``copy_strategy``; PostgreSQL 17, CREATE DATABASE, ``STRATEGY``): ``WAL_LOG``
  for the bare template ("the most efficient strategy in cases where the template database is
  small"; ``FILE_COPY`` would checkpoint the shared server twice per copy), ``FILE_COPY`` for a
  large seeded one, because ``WAL_LOG`` copies "block by block and each block is separately
  written to the write-ahead log": 14 modules copying the 392 MB library world at once spent over
  300 s each in it on the live server (wave W0 run 5, 192 setup timeouts). Its ``COMMENT`` records
  when it was made, which ``./opentr.sh test-cleanup`` reads to sweep what a killed worker left.
- **Builds are serialised** by a session advisory lock taken in the ``postgres`` database, which
  every worker and checkout on the server shares (advisory locks are local to their database).
- Templates with another key are evicted after ``EVICT_AFTER_S``.

The logic runs against ``AdminSql`` so it is unit-tested with a fake (``unit/startup/test_db_template.py``);
the real path is proven by ``unit/db/test_ddl_clone_isolation.py``.
"""

from __future__ import annotations

import ast
import hashlib
import itertools
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from contextlib import contextmanager
from contextlib import nullcontext
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import Protocol

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from tests.fixtures.db_locks import register_private_engine
from tests.fixtures.db_session_support import add_user
from tests.fixtures.db_session_support import rolled_back_session

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

    from app.models.user import User

_BACKEND_DIR = Path(__file__).resolve().parents[2]

#: The inputs that decide the migrated schema, relative to ``backend/``.
KEY_GLOBS = (
    "alembic/versions/**/*",
    "alembic/env.py",
    "app/db/**/*.py",
    "app/startup/migrate.py",
    "tests/fixtures/db_template.py",
)
TEMPLATE_PREFIX = "ot_tpl_"
CLONE_PREFIX = "ot_t_"
_TEMPLATE_SHAPE = re.compile(r"ot_tpl_[0-9a-f]{16}")
_BUILD_SHAPE = re.compile(r"ot_tpl_[0-9a-f]{16}_build")
_SAFE_NAME = re.compile(r"[a-z0-9_]+")
_LOCK_SQL = "SELECT pg_advisory_lock(hashtext('ot_tpl'))"
_UNLOCK_SQL = "SELECT pg_advisory_unlock(hashtext('ot_tpl'))"
#: Under pytest-timeout's 300 s, so a slow build fails with its own message, not a timeout.
MIGRATE_TIMEOUT_S = 270
BUILD_LOCK_TIMEOUT = "280s"
EVICT_AFTER_S = 7 * 24 * 3600
_CLONE_SEQ = itertools.count(1)


class TemplateUnavailableError(RuntimeError):
    """The template cannot be built or used; the message says how to fix it."""


class AdminSql(Protocol):
    """An autocommit connection to the maintenance database ``postgres``."""

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> list[tuple[Any, ...]]:
        """Run one statement; return its rows (empty for a statement that returns none)."""
        ...


class ConnectionAdmin:
    """``AdminSql`` over a SQLAlchemy connection (driver SQL, psycopg2 ``%(name)s`` params)."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def execute(self, sql: str, params: Mapping[str, Any] | None = None) -> list[tuple[Any, ...]]:
        """Run ``sql`` through ``exec_driver_sql``; return its rows.

        A statement interrupted by a ``BaseException`` (pytest-timeout's ``Failed``) leaves the
        connection invalidated, and SQLAlchemy refuses to reconnect until the transaction is
        rolled back ("Connection.invalidate", SQLAlchemy 2.0 docs). Rolling it back first lets
        the cleanup a ``finally`` runs next (``clone``'s drop) reconnect and finish, instead of
        raising ``PendingRollbackError`` over the original error.
        """
        if self._connection.invalidated:
            self._connection.rollback()
        result = (
            self._connection.exec_driver_sql(sql, dict(params))
            if params is not None
            else self._connection.exec_driver_sql(sql)
        )
        return [tuple(row) for row in result] if result.returns_rows else []


def _module_files(backend_dir: Path, module: str) -> set[Path]:
    """The file of ``module`` and the ``__init__`` of each package above it, as far as they exist."""
    parts = module.split(".")
    found: set[Path] = set()
    for depth in range(1, len(parts) + 1):
        base = backend_dir.joinpath(*parts[:depth])
        if (base / "__init__.py").is_file():
            found.add(base / "__init__.py")
        elif depth == len(parts) and base.with_suffix(".py").is_file():
            found.add(base.with_suffix(".py"))
    return found


def revision_app_imports(backend_dir: Path) -> set[Path]:
    """The ``app`` modules outside ``app/db`` that the revisions import (a constant they read).

    Only the revisions: ``app/db`` is already in the key, and the rest of ``app`` does not decide
    the schema. The scan is one level deep, so a constant a revision's own import re-exports from
    a third module is not followed; a revision that does that should import it from its source.
    ``from app.core import enums`` is read as the module ``app.core.enums`` as well as the package.
    """
    found: set[Path] = set()
    for revision in backend_dir.glob("alembic/versions/**/*.py"):
        try:
            tree = ast.parse(revision.read_bytes())
        except SyntaxError:  # the migrate step fails on it, with a better message
            continue
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            for module in modules:
                if module.split(".")[0] == "app" and not module.startswith("app.db"):
                    found |= _module_files(backend_dir, module)
    return found


def schema_key(server_facts: str, backend_dir: Path = _BACKEND_DIR) -> str:
    """sha256 over every key file (sorted path + content hash) and ``server_facts``.

    The key files are the ``KEY_GLOBS`` and the ``app`` modules the revisions import.
    """
    files = {
        path
        for pattern in KEY_GLOBS
        for path in backend_dir.glob(pattern)
        if path.is_file() and "__pycache__" not in path.parts
    } | revision_app_imports(backend_dir)
    digest = hashlib.sha256()
    for path in sorted(files):
        rel = path.relative_to(backend_dir).as_posix()
        digest.update(f"{rel}\0{hashlib.sha256(path.read_bytes()).hexdigest()}\n".encode())
    digest.update(server_facts.encode())
    return digest.hexdigest()


def server_facts(sql: AdminSql) -> str:
    """``server_version_num`` and the extension versions of the database ``sql`` is on."""
    version = sql.execute("SHOW server_version_num")[0][0]
    extensions = sql.execute("SELECT extname, extversion FROM pg_extension ORDER BY extname")
    return f"server_version_num={version};" + ";".join(f"{n}={v}" for n, v in extensions)


def template_name(key: str) -> str:
    """The template database for ``key``."""
    return f"{TEMPLATE_PREFIX}{key[:16]}"


def _ident(name: str) -> str:
    if not _SAFE_NAME.fullmatch(name):
        raise ValueError(f"refusing to quote a generated database name {name!r}")
    return f'"{name}"'


def check_can_create_databases(admin: AdminSql) -> None:
    """Fail with a fix line when the admin role can neither create databases nor is superuser."""
    rows = admin.execute(
        "SELECT current_user, rolsuper OR rolcreatedb FROM pg_roles WHERE rolname = current_user"
    )
    if not rows or not rows[0][1]:
        role = rows[0][0] if rows else "the migration role"
        raise TemplateUnavailableError(
            f"ddl_session needs CREATE DATABASE, and role {role!r} has neither CREATEDB nor "
            f'SUPERUSER. Fix: as a superuser run ALTER ROLE "{role}" CREATEDB; or point '
            "MIGRATION_DATABASE_URL at the database owner."
        )


def _is_ready(admin: AdminSql, name: str) -> bool:
    rows = admin.execute(
        "SELECT datistemplate AND NOT datallowconn FROM pg_database WHERE datname = %(n)s",
        {"n": name},
    )
    return bool(rows and rows[0][0])


def _drop(admin: AdminSql, name: str) -> None:
    """Drop ``name`` if it exists; a template must lose ``IS_TEMPLATE`` before it can go."""
    rows = admin.execute("SELECT datistemplate FROM pg_database WHERE datname = %(n)s", {"n": name})
    if rows and rows[0][0]:
        admin.execute(f"ALTER DATABASE {_ident(name)} WITH IS_TEMPLATE false")
    admin.execute(f"DROP DATABASE IF EXISTS {_ident(name)} WITH (FORCE)")


def _note(note: str | None, marker: str, field: str) -> float | None:
    try:
        data = json.loads(note or "")
    except ValueError:
        return None
    value = data.get(field) if isinstance(data, dict) and data.get(marker) else None
    return float(value) if isinstance(value, int | float) else None


def ensure_template(
    admin: AdminSql,
    key: str,
    migrate: Callable[[str], None],
    now: Callable[[], float] = time.time,
) -> str:
    """Return the ready template for ``key``, building it first if no one has.

    ``migrate(database)`` brings an empty database to head. A template is ready only once it is
    a template that allows no connections, which the build sets in its last statement, so a
    reader never sees a half-built one.
    """
    check_can_create_databases(admin)
    name = template_name(key)
    if _is_ready(admin, name):
        return name
    admin.execute(f"SET lock_timeout = '{BUILD_LOCK_TIMEOUT}'")
    admin.execute(_LOCK_SQL)
    try:
        if not _is_ready(admin, name):
            _build_template(admin, name, key, migrate, now())
        _evict_stale_templates(admin, keep=name, now=now())
    finally:
        admin.execute(_UNLOCK_SQL)
        admin.execute("RESET lock_timeout")
    return name


def _build_template(
    admin: AdminSql, name: str, key: str, migrate: Callable[[str], None], built_at: float
) -> None:
    build = f"{name}_build"
    # A run that died mid-build leaves these; only the lock holder builds, so nobody uses them.
    _drop(admin, build)
    _drop(admin, name)
    try:
        admin.execute(f"CREATE DATABASE {_ident(build)}")
        migrate(build)
        note = json.dumps({"ot_test_template": 1, "key": key, "built_at": built_at})
        admin.execute(f"COMMENT ON DATABASE {_ident(build)} IS %(c)s", {"c": note})
        admin.execute(f"ALTER DATABASE {_ident(build)} RENAME TO {_ident(name)}")
        admin.execute(
            f"ALTER DATABASE {_ident(name)} WITH IS_TEMPLATE true ALLOW_CONNECTIONS false"
        )
    finally:
        _drop(admin, build)


def _evict_stale_templates(admin: AdminSql, keep: str, now: float) -> None:
    """Drop templates of other keys built over ``EVICT_AFTER_S`` ago, and dead builds."""
    rows = admin.execute("SELECT datname, shobj_description(oid, 'pg_database') FROM pg_database")
    for datname, note in rows:
        if datname == keep:
            continue
        if _BUILD_SHAPE.fullmatch(datname):
            _drop(admin, datname)  # we hold the build lock, so no build is running
            continue
        built_at = _note(note, "ot_test_template", "built_at")
        if _TEMPLATE_SHAPE.fullmatch(datname) and built_at is not None:
            if now - built_at > EVICT_AFTER_S:
                _drop(admin, datname)


#: A template larger than this is copied at file level. The bare migrated template is far below
#: it; the library world (``plan_worlds.LIBRARY_SEED``) is 392 MB.
FILE_COPY_OVER_BYTES = 128 * 1024 * 1024


def copy_strategy(admin: AdminSql, template: str) -> str:
    """``FILE_COPY`` for a large ``template``, else ``WAL_LOG`` (see the module docstring)."""
    rows = admin.execute("SELECT pg_database_size(%(n)s)", {"n": template})
    return "FILE_COPY" if rows and rows[0][0] > FILE_COPY_OVER_BYTES else "WAL_LOG"


def clone_comment(worker: str, now: float) -> str:
    """The ``COMMENT ON DATABASE`` of a clone; ``test_artifact_sweep`` reads ``created_at``."""
    return json.dumps({"ot_test_clone": 1, "created_at": now, "worker": worker, "pid": os.getpid()})


#: Copies of a large template alive at once, across every worker of every checkout on the server.
#: Each is a full on-disk copy (the 392 MB library world), so the data volume holds at most this
#: many plus the templates, whatever the worker count. Run 4 (D-027): 16+ workers each held one,
#: and the stack's 4 GB data volume ran out (126 setup errors, "No space left on device").
LARGE_CLONE_SLOTS = 8
#: Longer than a plan module takes, under pytest-timeout's 300 s so a stuck slot fails with its name.
CLONE_SLOT_WAIT_S = 240.0
_SLOT_POLL_S = 0.5
_SLOT_LOCK_SQL = "SELECT pg_try_advisory_lock(hashtext('ot_clone_slot'), %(i)s)"
_SLOT_UNLOCK_SQL = "SELECT pg_advisory_unlock(hashtext('ot_clone_slot'), %(i)s)"
_MIB = 2**20


@contextmanager
def _clone_slot(
    admin: AdminSql, sleep: Callable[[float], None], clock: Callable[[], float]
) -> Iterator[int]:
    """Hold one of ``LARGE_CLONE_SLOTS`` session advisory locks (in ``postgres``, shared by all).

    A session lock ends with its connection, so a worker that dies frees its slot.
    """
    deadline = clock() + CLONE_SLOT_WAIT_S
    while True:
        for slot in range(LARGE_CLONE_SLOTS):
            if admin.execute(_SLOT_LOCK_SQL, {"i": slot})[0][0]:
                break
        else:
            if clock() >= deadline:
                raise TemplateUnavailableError(
                    f"every one of the {LARGE_CLONE_SLOTS} clone slots stayed taken for "
                    f"{CLONE_SLOT_WAIT_S:.0f} s: other workers hold copies of the seeded world "
                    "and none finished. `SELECT datname FROM pg_database WHERE datname LIKE "
                    "'ot_t_%'` lists them."
                )
            sleep(_SLOT_POLL_S)
            continue
        break
    try:
        yield slot
    finally:
        admin.execute(_SLOT_UNLOCK_SQL, {"i": slot})


def clone_failure_report(admin: AdminSql, template: str, strategy: str) -> str:
    """What was on the server when a copy failed: the live clones, their sizes, the total.

    The failure is usually "No space left on device", and the log of run 4 could not say what
    filled the volume. Sizes are ``pg_database_size``, which is what the data directory holds.
    """
    rows = admin.execute(
        "SELECT datname, pg_database_size(datname) FROM pg_database ORDER BY 2 DESC"
    )
    clones = [(name, size) for name, size in rows if name.startswith(CLONE_PREFIX)]
    largest = ", ".join(f"{name} {size // _MIB} MiB" for name, size in clones[:5])
    return (
        f"clone failed ({strategy} of template {template}): "
        f"{len(clones)} live clone databases hold {sum(s for _, s in clones) // _MIB} MiB; "
        f"all {len(rows)} databases on the server hold {sum(s for _, s in rows) // _MIB} MiB"
        + (f"; largest clones: {largest}" if largest else "")
    )


@contextmanager
def clone(
    admin: AdminSql,
    template: str,
    *,
    worker: str,
    now: float,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[str]:
    """Copy ``template`` into a new database for the ``with`` body, then drop it.

    A file-level copy of a large template first takes one of ``LARGE_CLONE_SLOTS`` slots and
    keeps it until the copy is dropped.
    """
    slug = re.sub(r"[^a-z0-9]", "", worker.lower()) or "main"
    name = f"{CLONE_PREFIX}{slug}_{os.getpid()}_{next(_CLONE_SEQ)}_{uuid.uuid4().hex[:8]}"
    strategy = copy_strategy(admin, template)
    with (
        _clone_slot(admin, sleep, clock) if strategy == "FILE_COPY" else nullcontext(),
        _copy_dropped_after(admin, template, name, strategy, worker, now),
    ):
        yield name


@contextmanager
def _copy_dropped_after(
    admin: AdminSql, template: str, name: str, strategy: str, worker: str, now: float
) -> Iterator[None]:
    try:
        try:
            admin.execute(
                f"CREATE DATABASE {_ident(name)} TEMPLATE {_ident(template)} STRATEGY {strategy}"
            )
        except Exception as exc:
            # A report that itself fails must not hide the copy error.
            with suppress(Exception):
                exc.add_note(clone_failure_report(admin, template, strategy))
            raise
        admin.execute(
            f"COMMENT ON DATABASE {_ident(name)} IS %(c)s", {"c": clone_comment(worker, now)}
        )
        yield
    finally:
        _drop(admin, name)


def _on_database(url: str, database: str) -> str:
    return make_url(url).set(database=database).render_as_string(hide_password=False)


def run_migrate_step(database: str, database_url: str, migration_url: str) -> None:
    """Run the compose ``migrate`` entry against ``database`` (``--no-seed``: schema only).

    The seed (admin user, default tags, prompts) is not schema, reads its own environment and
    is not in the key; the throwaway database the suite is proven on has none either.
    """
    env = dict(os.environ)
    env["POSTGRES_DB"] = database
    env["DATABASE_URL"] = _on_database(database_url, database)
    env["MIGRATION_DATABASE_URL"] = _on_database(migration_url, database)
    argv = [sys.executable, "-m", "app.startup.migrate", "--no-seed"]
    try:
        done = subprocess.run(
            argv,
            cwd=_BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=MIGRATE_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TemplateUnavailableError(
            f"building the test template took over {MIGRATE_TIMEOUT_S} s: {exc}"
        ) from exc
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "")[-4000:]
        raise TemplateUnavailableError(
            f"`{' '.join(argv[1:])}` on {database} exited {done.returncode}:\n{tail}"
        )


def _admin_engine(url: str) -> Engine:
    engine = create_engine(
        make_url(url).set(database="postgres"), poolclass=NullPool, isolation_level="AUTOCOMMIT"
    )
    register_private_engine(engine)
    return engine


def ensure_ready_template() -> str:
    """Return the ready template of the configured server, building it if no one has.

    Raises ``TemplateUnavailableError`` with a fix line when it cannot be built or used.
    """
    from app.core.config import settings

    shared = create_engine(
        settings.MIGRATION_DATABASE_URL, poolclass=NullPool, isolation_level="AUTOCOMMIT"
    )
    register_private_engine(shared)
    admin = _admin_engine(settings.MIGRATION_DATABASE_URL)
    try:
        with shared.connect() as conn:
            facts = server_facts(ConnectionAdmin(conn))
        with admin.connect() as conn:
            return ensure_template(
                ConnectionAdmin(conn),
                schema_key(facts),
                lambda build: run_migrate_step(
                    build, settings.DATABASE_URL, settings.MIGRATION_DATABASE_URL
                ),
            )
    finally:
        shared.dispose()
        admin.dispose()


@pytest.fixture(scope="session")
def ddl_template() -> str:
    """This worker's handle on the ready template (built by whichever process got there first)."""
    try:
        return ensure_ready_template()
    except TemplateUnavailableError as exc:
        pytest.fail(str(exc), pytrace=False)


@pytest.fixture(scope="module")
def ddl_engine(ddl_template: str) -> Iterator[Engine]:
    """An engine on this module's clone (``NullPool``: nothing outlives the module)."""
    from app.core.config import settings

    admin = _admin_engine(settings.MIGRATION_DATABASE_URL)
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    try:
        with (
            admin.connect() as conn,
            clone(ConnectionAdmin(conn), ddl_template, worker=worker, now=time.time()) as name,
        ):
            engine = create_engine(
                make_url(settings.DATABASE_URL).set(database=name), poolclass=NullPool
            )
            register_private_engine(engine)
            try:
                yield engine
            finally:
                engine.dispose()
    finally:
        admin.dispose()


@pytest.fixture
def ddl_session(ddl_engine: Engine) -> Iterator[Session]:
    """``db_session`` on the clone: same savepoint isolation, and no DDL isolation lock."""
    with rolled_back_session(ddl_engine) as session:
        yield session


@pytest.fixture
def ddl_normal_user(ddl_session: Session) -> User:
    """``normal_user``, in the clone."""
    return add_user(ddl_session, kind="user")


@pytest.fixture
def ddl_admin_user(ddl_session: Session) -> User:
    """``admin_user``, in the clone."""
    return add_user(ddl_session, kind="admin")
