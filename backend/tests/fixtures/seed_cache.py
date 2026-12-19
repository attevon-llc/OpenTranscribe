"""Seed once, keep it, copy it: a cached, seeded copy of the migrated template per recipe.

A plan test needs thousands of rows so the planner has something to weigh. Seeding them in a
function-scoped fixture rebuilt the world for every test (``test_voiceprint_upgrade_query_plans``
spent 40-88 s per test on it). A module declares its seed as data instead::

    def _seed(conn: Connection) -> dict[str, Any]:
        ...                                  # the SQL the old fixture ran, unchanged
        return {"user": user_id}             # what the tests read back: JSON only

    PLAN_SEED = Seed(_seed, defer_foreign_keys=("speaker",))

and its tests take ``seed_session`` (a rolled-back session on the module's copy) and
``seed_handle`` (the mapping ``_seed`` returned).

- **Template** ``ot_seed_<key16>``: a ``WAL_LOG`` copy of the bare template
  (``fixtures/db_template.py``), the recipe run on it, then ``VACUUM (ANALYZE)`` of every table
  holding rows. Statistics live in ``pg_statistic`` inside the database, so every copy carries
  them. Then ``IS_TEMPLATE true ALLOW_CONNECTIONS false``: "no other sessions can be connected to
  the template database while it is being copied" (PostgreSQL 17, CREATE DATABASE, Notes).
- **Key**: the recipe id (``module:qualname``), the bare template's name (a function of
  ``db_template.schema_key``), the sha256 of the recipe's source file, of each ``Seed.sources``
  file and of this file, and the UTC date when ``time_relative``.
- **Handle**: the recipe's return value, stored as JSON in ``COMMENT ON DATABASE`` and read back
  with ``shobj_description(oid, 'pg_database')``, so no registry database is needed. A value made
  at import time (``uuid4()``) and shared by seed and test must come back through it.
- **Deferred foreign keys** (PostgreSQL 17, "Populating a Database", "Remove Foreign Key
  Constraints"): every foreign key whose referencing or referenced table is named is saved with
  ``pg_get_constraintdef`` and dropped before the recipe, then re-added with the same name. A
  plain ``ADD CONSTRAINT`` "will cause a scan of the table to verify that all existing rows in
  the table satisfy the new constraint" (ALTER TABLE), so every seeded row is still checked, and
  the build fails unless the same constraints come back, all valid.
- **Builds** of one recipe are serialised by a session advisory lock in the ``postgres``
  database; a ready template is used without it. A template older than ``EVICT_AFTER_S``, or one
  of the same recipe with another key, is evicted under that lock.

The design (recipe as data, deferred foreign keys re-added validated, ``conparentid = 0``, the
handle) is OpenProcessor's ``docs/design/db_test_speed_plan.md`` section 5.3, adapted to one
shared server with the handle in the database comment instead of a registry database.

**One module name**: ``tests.fixtures.seed_cache``, both for conftest's ``pytest_plugins`` and
for ``from tests.fixtures.seed_cache import Seed`` (mypy resolves that name; ``fixtures.*`` is not
on its path). A second module object (``fixtures.seed_cache``) has a second ``Seed`` class, so
``seeded_db`` would refuse a ``PLAN_SEED`` made with the other one; that import is refused below.

The logic runs against ``AdminSql`` so it is unit-tested with a fake (``unit/tooling/test_seed_cache.py``);
the real path is proven by ``unit/core/test_seed_cache_db.py``.
"""

from __future__ import annotations

import functools
import hashlib
import importlib
import inspect
import json
import os
import re
import sys
import threading
import time
import types
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from datetime import date
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import NamedTuple

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from tests.fixtures.db_locks import register_private_engine
from tests.fixtures.db_session_support import rolled_back_session
from tests.fixtures.db_template import BUILD_LOCK_TIMEOUT
from tests.fixtures.db_template import EVICT_AFTER_S
from tests.fixtures.db_template import MIGRATE_TIMEOUT_S
from tests.fixtures.db_template import AdminSql
from tests.fixtures.db_template import ConnectionAdmin
from tests.fixtures.db_template import TemplateUnavailableError
from tests.fixtures.db_template import _admin_engine
from tests.fixtures.db_template import _drop
from tests.fixtures.db_template import _ident
from tests.fixtures.db_template import check_can_create_databases
from tests.fixtures.db_template import clone
from tests.fixtures.db_template import ensure_ready_template

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session

if __name__ == "fixtures.seed_cache":
    # A second module object has its own `Seed` class, and `seeded_db`'s isinstance check would
    # refuse every module's PLAN_SEED (wave Dec-13: 109 setup errors, no plan test ran).
    raise ImportError(
        "import this module as `tests.fixtures.seed_cache`, not `fixtures.seed_cache`"
    )

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_THIS_FILE = Path(__file__).resolve()
SEED_PREFIX = "ot_seed_"
_SEED_SHAPE = re.compile(r"ot_seed_[0-9a-f]{16}")
_BUILD_SHAPE = re.compile(r"ot_seed_[0-9a-f]{16}_build")
_SEED_MARKER = "ot_test_seed"
_BUILD_MARKER = "ot_test_seed_build"
#: A build of another recipe this old is a killed worker's leftover (a build runs inside one
#: test's 300 s timeout).
DEAD_BUILD_AFTER_S = 3600


class SeedUnavailableError(RuntimeError):
    """The seed cannot be built or used; the message says why."""


@dataclass(frozen=True)
class Seed:
    """A module's plan world, declared as data (module attribute ``PLAN_SEED``).

    Attributes:
        recipe: Writes the rows on an AUTOCOMMIT connection to the database being built and
            returns the handle (JSON-serialisable) the tests read. It writes only rows in that
            database: no files, no environment, nothing outside it.
        defer_foreign_keys: Tables whose foreign keys (both directions) are dropped for the load
            and re-added, validated, after it.
        time_relative: The recipe writes ``now()``-relative times the tests depend on, so the
            key includes the UTC date and the template is rebuilt daily.
        sources: Further objects (functions, modules) the recipe calls whose source decides the
            rows, e.g. an app repository function; their files join the key.
    """

    recipe: Callable[[Connection], Mapping[str, Any]]
    defer_foreign_keys: tuple[str, ...] = ()
    time_relative: bool = False
    sources: tuple[Callable[..., Any] | types.ModuleType, ...] = ()

    @property
    def recipe_id(self) -> str:
        """``module:qualname`` of the recipe."""
        return f"{self.recipe.__module__}:{self.recipe.__qualname__}"

    def source_files(self) -> list[Path]:
        """The files whose content decides the seeded rows (this module's file included)."""
        files = {_THIS_FILE}
        for obj in (self.recipe, *self.sources):
            path = inspect.getsourcefile(obj)
            if path is None:
                raise SeedUnavailableError(f"no source file for {obj!r}; it cannot join the key")
            files.add(Path(path).resolve())
        return sorted(files)


def _rel(path: Path) -> str:
    """``path`` relative to ``backend/`` (the same in every checkout), else its name."""
    try:
        return path.relative_to(_BACKEND_DIR).as_posix()
    except ValueError:
        return path.name


def seed_key(recipe_id: str, base: str, sources: Iterable[Path], day: date | None) -> str:
    """sha256 over the recipe id, the bare template, each source file's content, and ``day``."""
    digest = hashlib.sha256(f"recipe={recipe_id}\0base={base}\0".encode())
    for path in sorted(set(sources)):
        digest.update(f"{_rel(path)}\0{hashlib.sha256(path.read_bytes()).hexdigest()}\n".encode())
    if day is not None:
        digest.update(f"day={day.isoformat()}".encode())
    return digest.hexdigest()


def key_for(seed: Seed, base: str, today: Callable[[], date] | None = None) -> str:
    """The key of ``seed`` on the bare template ``base``."""
    day = (today or (lambda: datetime.now(UTC).date()))() if seed.time_relative else None
    return seed_key(seed.recipe_id, base, seed.source_files(), day)


def seed_template_name(key: str) -> str:
    """The template database for ``key``."""
    return f"{SEED_PREFIX}{key[:16]}"


def seed_note(recipe_id: str, key: str, built_at: float, handle: Mapping[str, Any]) -> str:
    """The template's ``COMMENT``: what built it, when, and the handle."""
    if not isinstance(handle, Mapping):
        raise SeedUnavailableError(f"{recipe_id} returned {type(handle).__name__}, not a mapping")
    try:
        return json.dumps(
            {
                _SEED_MARKER: 1,
                "recipe": recipe_id,
                "key": key,
                "built_at": built_at,
                "handle": dict(handle),
            },
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise SeedUnavailableError(
            f"{recipe_id} returned a handle that is not JSON ({exc}); return ids, strings and "
            "numbers (str() a UUID)"
        ) from exc


def read_note(note: str | None) -> dict[str, Any] | None:
    """The parsed ``COMMENT`` of a seed template, or ``None`` for anything else."""
    try:
        data = json.loads(note or "")
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get(_SEED_MARKER):
        return None
    if not isinstance(data.get("built_at"), int | float) or not isinstance(
        data.get("handle"), dict
    ):
        return None
    return data


def _ready_note(admin: AdminSql, name: str) -> dict[str, Any] | None:
    rows = admin.execute(
        "SELECT datistemplate AND NOT datallowconn, shobj_description(oid, 'pg_database') "
        "FROM pg_database WHERE datname = %(n)s",
        {"n": name},
    )
    return read_note(rows[0][1]) if rows and rows[0][0] else None


def _usable(note: dict[str, Any] | None, key: str, now: float) -> bool:
    return bool(note and note.get("key") == key and now - note["built_at"] <= EVICT_AFTER_S)


@dataclass(frozen=True)
class SeedTemplate:
    """A ready seed template and the handle its recipe returned."""

    name: str
    handle: dict[str, Any]
    built: bool


def _lock_params(recipe_id: str) -> dict[str, str]:
    return {"k": f"ot_seed:{recipe_id}"}


_LOCK_SQL = "SELECT pg_advisory_lock(hashtext(%(k)s))"
_UNLOCK_SQL = "SELECT pg_advisory_unlock(hashtext(%(k)s))"


def ensure_seed(
    admin: AdminSql,
    seed: Seed,
    key: str,
    base: str,
    build: Callable[[str], Mapping[str, Any]],
    now: Callable[[], float] = time.time,
) -> SeedTemplate:
    """Return the ready seed template for ``key``, building it from ``base`` first if needed.

    ``build(database)`` runs the recipe on ``database`` (``run_recipe``) and returns the handle;
    it must close its connections, since the build is renamed afterwards.
    """
    check_can_create_databases(admin)
    name = seed_template_name(key)
    note = _ready_note(admin, name)
    if note is not None and _usable(note, key, now()):
        return SeedTemplate(name, note["handle"], built=False)
    lock = _lock_params(seed.recipe_id)
    admin.execute(f"SET lock_timeout = '{BUILD_LOCK_TIMEOUT}'")
    admin.execute(_LOCK_SQL, lock)
    try:
        note = _ready_note(admin, name)
        built = note is None or not _usable(note, key, now())
        if built:
            note = _build_seed(admin, seed, name, key, base, build, now())
        _evict_stale_seeds(admin, seed.recipe_id, keep=name, now=now())
    finally:
        admin.execute(_UNLOCK_SQL, lock)
        admin.execute("RESET lock_timeout")
    assert note is not None
    return SeedTemplate(name, note["handle"], built=built)


def _build_seed(
    admin: AdminSql,
    seed: Seed,
    name: str,
    key: str,
    base: str,
    build: Callable[[str], Mapping[str, Any]],
    built_at: float,
) -> dict[str, Any]:
    target = f"{name}_build"
    # A build that died leaves these; only this recipe's lock holder builds them.
    _drop(admin, target)
    _drop(admin, name)
    try:
        admin.execute(f"CREATE DATABASE {_ident(target)} TEMPLATE {_ident(base)} STRATEGY WAL_LOG")
        started = {_BUILD_MARKER: 1, "recipe": seed.recipe_id, "started_at": built_at}
        admin.execute(f"COMMENT ON DATABASE {_ident(target)} IS %(c)s", {"c": json.dumps(started)})
        note = seed_note(seed.recipe_id, key, built_at, build(target))
        admin.execute(f"COMMENT ON DATABASE {_ident(target)} IS %(c)s", {"c": note})
        admin.execute(f"ALTER DATABASE {_ident(target)} RENAME TO {_ident(name)}")
        admin.execute(
            f"ALTER DATABASE {_ident(name)} WITH IS_TEMPLATE true ALLOW_CONNECTIONS false"
        )
    finally:
        _drop(admin, target)
    parsed = read_note(note)
    assert parsed is not None
    return parsed


def _evict_stale_seeds(admin: AdminSql, recipe_id: str, keep: str, now: float) -> None:
    """Drop seed templates over ``EVICT_AFTER_S`` old, this recipe's templates of other keys,
    this recipe's dead builds, and other recipes' builds over ``DEAD_BUILD_AFTER_S`` old."""
    rows = admin.execute("SELECT datname, shobj_description(oid, 'pg_database') FROM pg_database")
    for datname, comment in rows:
        if datname == keep:
            continue
        if _BUILD_SHAPE.fullmatch(datname):
            started = _build_started(comment)
            mine = started is not None and started[0] == recipe_id
            if mine or started is None or now - started[1] > DEAD_BUILD_AFTER_S:
                _drop(admin, datname)
            continue
        note = read_note(comment)
        if not _SEED_SHAPE.fullmatch(datname) or note is None:
            continue
        if note.get("recipe") == recipe_id or now - note["built_at"] > EVICT_AFTER_S:
            _drop(admin, datname)


def _build_started(comment: str | None) -> tuple[str, float] | None:
    try:
        data = json.loads(comment or "")
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get(_BUILD_MARKER):
        return None
    started = data.get("started_at")
    if not isinstance(started, int | float):
        return None
    return str(data.get("recipe")), float(started)


# --- running a recipe -----------------------------------------------------------------------


class ForeignKey(NamedTuple):
    """One saved foreign key: its table, its name and its definition (both quoted as needed)."""

    table: str
    name: str
    definition: str


#: Foreign keys touching the named tables in either direction. ``conparentid = 0`` leaves out a
#: partition's cloned constraint, which cannot be dropped alone and comes back with its parent.
_FOREIGN_KEYS_SQL = """
    WITH named AS (
        SELECT to_regclass(quote_ident(t)) AS oid FROM unnest(CAST(%(t)s AS text[])) AS t
    )
    SELECT c.conrelid::regclass::text, quote_ident(c.conname), pg_get_constraintdef(c.oid),
           c.convalidated
    FROM pg_constraint c
    WHERE c.contype = 'f' AND c.conparentid = 0
      AND (c.conrelid IN (SELECT oid FROM named) OR c.confrelid IN (SELECT oid FROM named))
    ORDER BY 1, 2
"""
_MISSING_TABLES_SQL = (
    "SELECT t FROM unnest(CAST(%(t)s AS text[])) AS t WHERE to_regclass(quote_ident(t)) IS NULL"
)
#: Ordinary and partitioned tables outside the system catalogs (a partition is vacuumed with its
#: parent; TOAST tables are relkind 't' and go with their table).
_TABLES_SQL = """
    SELECT c.oid::regclass::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
    ORDER BY 1
"""


def _foreign_keys(sql: AdminSql, tables: tuple[str, ...]) -> list[tuple[ForeignKey, bool]]:
    return [
        (ForeignKey(table, name, definition), bool(valid))
        for table, name, definition, valid in sql.execute(_FOREIGN_KEYS_SQL, {"t": list(tables)})
    ]


def drop_foreign_keys(sql: AdminSql, tables: tuple[str, ...]) -> list[ForeignKey]:
    """Save and drop every foreign key whose referencing or referenced table is in ``tables``."""
    if not tables:
        return []
    missing = [row[0] for row in sql.execute(_MISSING_TABLES_SQL, {"t": list(tables)})]
    if missing:
        raise SeedUnavailableError(f"defer_foreign_keys names no such table: {missing}")
    saved: list[ForeignKey] = []
    for fk, valid in _foreign_keys(sql, tables):
        if not valid:
            # Re-adding it validated would change the schema; re-adding it NOT VALID would leave
            # the seeded rows unchecked. Neither is acceptable, so refuse.
            raise SeedUnavailableError(
                f"{fk.table}.{fk.name} is NOT VALID in the template; do not defer {tables}"
            )
        saved.append(fk)
    for fk in saved:
        sql.execute(f"ALTER TABLE {fk.table} DROP CONSTRAINT {fk.name}")
    return saved


def restore_foreign_keys(sql: AdminSql, saved: list[ForeignKey], tables: tuple[str, ...]) -> None:
    """Re-add ``saved`` (each ``ADD CONSTRAINT`` scans its table), then prove the same set is
    back and every one of them is valid."""
    for fk in saved:
        sql.execute(f"ALTER TABLE {fk.table} ADD CONSTRAINT {fk.name} {fk.definition}")
    if not tables:
        return
    now = _foreign_keys(sql, tables)
    back = {fk for fk, _ in now}
    invalid = sorted(fk.name for fk, valid in now if not valid)
    if back != set(saved) or invalid:
        raise SeedUnavailableError(
            f"the foreign keys of {tables} did not come back as they were: missing "
            f"{sorted(f.name for f in set(saved) - back)}, extra "
            f"{sorted(f.name for f in back - set(saved))}, not valid {invalid}"
        )


def vacuum_analyze_loaded(sql: AdminSql) -> list[str]:
    """``VACUUM (ANALYZE)`` every table that holds a row; return them.

    "Run ANALYZE Afterwards" (Populating a Database); the VACUUM sets the visibility map, as
    on a table that has been live for a while. Empty tables are left never-analysed, as they are
    in a fresh database.
    """
    loaded = [
        table
        for (table,) in sql.execute(_TABLES_SQL)
        if sql.execute(f"SELECT EXISTS (SELECT 1 FROM {table})")[0][0]
    ]
    if loaded:
        sql.execute(f"VACUUM (ANALYZE) {', '.join(loaded)}")
    return loaded


def run_recipe(conn: Connection, seed: Seed) -> dict[str, Any]:
    """Run ``seed`` on ``conn`` (AUTOCOMMIT, the database being built): defer, load, restore,
    vacuum and analyse. Returns the handle."""
    sql = ConnectionAdmin(conn)
    saved = drop_foreign_keys(sql, seed.defer_foreign_keys)
    handle = seed.recipe(conn)
    restore_foreign_keys(sql, saved, seed.defer_foreign_keys)
    vacuum_analyze_loaded(sql)
    return dict(handle)


def _build_on(database: str, seed: Seed, migration_url: str) -> dict[str, Any]:
    """Run ``seed`` on ``database`` as the migration role (it owns the tables it alters)."""
    engine = create_engine(make_url(migration_url).set(database=database), poolclass=NullPool)
    register_private_engine(engine)
    try:
        with engine.connect() as raw:
            return run_recipe(raw.execution_options(isolation_level="AUTOCOMMIT"), seed)
    finally:
        engine.dispose()


# --- scheduling -----------------------------------------------------------------------------

#: The ``xdist_group`` prefix that keeps a seeded module on one worker.
SEED_GROUP_PREFIX = "plan_seed:"


def seed_group(item: Any) -> str | None:
    """The ``xdist_group`` a seeded module's test needs, or ``None`` (no seed, or grouped already).

    ``seeded_db`` is module-scoped, so every worker that runs one of a module's tests makes its
    own copy of the seed template; the library world is 392 MB, and under ``--dist loadgroup``
    the tests of a module spread over every worker. Wave W0 run 3 (2026-12-17): the plan modules
    of the library world started up to ten copies each at once, each copy took minutes, and 40
    setups hit the 300 s timeout inside ``CREATE DATABASE``. One group per module makes one copy.
    """
    module: Any = getattr(item, "module", None)
    if not isinstance(getattr(module, "PLAN_SEED", None), Seed):
        return None
    if any(True for _ in item.iter_markers("xdist_group")):
        return None
    return f"{SEED_GROUP_PREFIX}{module.__name__}"


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Group each seeded module's tests (before xdist reads the groups into the node ids)."""
    for item in items:
        group = seed_group(item)
        if group is not None:
            item.add_marker(pytest.mark.xdist_group(group))


# --- fixtures -------------------------------------------------------------------------------


# --- controller prebuild ----------------------------------------------------------------------

#: Set by ``scripts/test/run-backend-tests.sh --throwaway-db`` once its database is migrated.
PREBUILD_ENV = "OT_TEST_PREBUILD_SEEDS"
#: The shared world most plan modules declare as ``PLAN_SEED`` (33 of them on 2026-12-18).
PREBUILD_SEEDS = ("plan_worlds:LIBRARY_SEED",)
_PREBUILD: list[threading.Thread] = []


def prebuild_seeds(specs: Iterable[str] = PREBUILD_SEEDS) -> list[str]:
    """Build the bare template, then each ``module:attribute`` seed; return the ready names."""
    from app.core.config import settings

    base = ensure_ready_template()
    ready: list[str] = []
    admin = _admin_engine(settings.MIGRATION_DATABASE_URL)
    try:
        for spec in specs:
            module, attribute = spec.split(":")
            seed = getattr(importlib.import_module(module), attribute)
            with admin.connect() as conn:
                built = ensure_seed(
                    ConnectionAdmin(conn),
                    seed,
                    key_for(seed, base),
                    base,
                    functools.partial(
                        _build_on, seed=seed, migration_url=settings.MIGRATION_DATABASE_URL
                    ),
                )
            ready.append(built.name)
    finally:
        admin.dispose()
    return ready


def pytest_sessionstart(session: pytest.Session) -> None:
    """In the xdist controller, build the shared plan world in a thread while workers collect.

    Wave I (48 workers): 25 plan modules each spent 60 to 90 s in setup waiting for ONE build of
    the library world (``unit/jobs/test_job_query_plans.py`` alone: 76 s setup, 0.25 s of calls),
    about 2,000 worker-seconds. Every worker first collects the whole suite (about a minute) and
    the controller collects nothing, so the build moves into time no worker was using. The
    workers' ``ensure_seed`` finds it ready, or waits on the same build lock as before. A failure
    is only reported here; the fixture repeats the build and fails the test with the reason.
    """
    config = session.config
    if os.environ.get(PREBUILD_ENV) != "1" or hasattr(config, "workerinput"):
        return
    if not getattr(config.option, "numprocesses", None) or config.option.collectonly:
        return

    def _build() -> None:
        try:
            prebuild_seeds()
        except (
            TemplateUnavailableError,
            SeedUnavailableError,
            SQLAlchemyError,
            ImportError,
        ) as exc:
            sys.stderr.write(f"seed_cache: controller prebuild failed ({exc}); workers build\n")

    thread = threading.Thread(target=_build, name="seed-prebuild", daemon=True)
    thread.start()
    _PREBUILD.append(thread)


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Wait for a controller prebuild so its connections close before the server goes away."""
    del session
    for thread in _PREBUILD:
        thread.join(timeout=MIGRATE_TIMEOUT_S)


@pytest.fixture(scope="module")
def seeded_db(request: pytest.FixtureRequest, ddl_template: str) -> Iterator[tuple[Engine, Any]]:
    """``(engine, handle)`` for this module's copy of its ``PLAN_SEED`` template."""
    from app.core.config import settings

    seed = getattr(request.module, "PLAN_SEED", None)
    if not isinstance(seed, Seed):
        pytest.fail(
            f"{request.module.__name__} uses seeded_db but declares no PLAN_SEED = Seed(...)"
        )
    admin = _admin_engine(settings.MIGRATION_DATABASE_URL)
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    try:
        with admin.connect() as conn:
            sql = ConnectionAdmin(conn)
            try:
                ready = ensure_seed(
                    sql,
                    seed,
                    key_for(seed, ddl_template),
                    ddl_template,
                    lambda target: _build_on(target, seed, settings.MIGRATION_DATABASE_URL),
                )
            except SeedUnavailableError as exc:
                pytest.fail(str(exc), pytrace=False)
            with clone(sql, ready.name, worker=worker, now=time.time()) as name:
                engine = create_engine(
                    make_url(settings.DATABASE_URL).set(database=name), poolclass=NullPool
                )
                register_private_engine(engine)
                try:
                    yield engine, types.MappingProxyType(ready.handle)
                finally:
                    engine.dispose()
    finally:
        admin.dispose()


@pytest.fixture(scope="module")
def seed_handle(seeded_db: tuple[Engine, Any]) -> Any:
    """The read-only handle this module's recipe returned."""
    return seeded_db[1]


@pytest.fixture
def seed_session(seeded_db: tuple[Engine, Any]) -> Iterator[Session]:
    """``db_session`` on the module's seeded copy: savepoint isolation, rolled back, no lock."""
    with rolled_back_session(seeded_db[0]) as session:
        yield session
