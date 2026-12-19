"""Shared helper for the per-revision detection-arm tests.

Every ``test_v3NN_migration_consistency.py`` asserts that
``_detect_schema_version()`` recognises the live (fully-migrated) test database. The
naive form — ``== REVISION`` — is only true while that revision is head, so each new
revision silently turned its predecessor's test red. Three were already failing that
way before this helper existed.

What the assertion is actually *for* is that the ladder never stamps a database
**lower** than the revision whose markers it carries: stamping low is the failure that
silently skips DDL. So compare positions in the chain instead of identities.
"""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

from sqlalchemy import Table
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine import make_url

_VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"


def _chain_order() -> list[str]:
    """Revision ids oldest-first, read from the alembic chain itself."""
    from alembic.script import ScriptDirectory

    from app.db.migrations import get_alembic_config

    config = get_alembic_config()
    backend_dir = Path(__file__).resolve().parents[3]
    config.set_main_option("script_location", str(backend_dir / "alembic"))
    scripts = ScriptDirectory.from_config(config)
    return [rev.revision for rev in reversed(list(scripts.walk_revisions()))]


def assert_detected_at_or_after(conn, tables: list[str], revision: str) -> str:
    """Assert the untracked-DB detector stamps *revision* or something later.

    Args:
        conn: Live connection to the migrated test database.
        tables: Table names, as ``_detect_schema_version`` expects.
        revision: The revision under test.

    Returns:
        The revision the detector actually chose, for further assertions.
    """
    from app.db.migrations import _detect_schema_version

    detected = _detect_schema_version(conn, tables)
    order = _chain_order()
    assert detected in order, f"detector returned an unknown revision {detected!r}"
    assert order.index(detected) >= order.index(revision), (
        f"a schema carrying {revision}'s markers was stamped {detected!r}, which is "
        "EARLIER in the chain — that database would never receive the missing DDL"
    )
    return detected


class _NamedObjectsCatalog:
    """A ``Catalog`` that holds exactly the named objects, so a probe's keys can be read off.

    Every question is answered from the sets handed in; anything not named is absent. No
    database is involved: what is checked is WHICH object a probe asks for.
    """

    def __init__(
        self,
        *,
        constraints: frozenset[str],
        indexes: frozenset[str],
        triggers: frozenset[str],
        functions: frozenset[str],
    ) -> None:
        self._constraints = constraints
        self._indexes = indexes
        self._triggers = triggers
        self._functions = functions

    def has_column(self, table: str, column: str) -> bool:
        return False

    def has_varchar_column(self, table: str, column: str) -> bool:
        return False

    def has_non_native_uuid_column(self) -> bool:
        return False

    def has_index(self, name: str, *, table: str | None = None) -> bool:
        return name in self._indexes

    def has_constraint(
        self,
        name: str,
        *,
        definition_contains: str | None = None,
        on_delete_set_null: bool = False,
    ) -> bool:
        return name in self._constraints

    def has_set_null_foreign_key(self, table: str, referenced: str) -> bool:
        return False

    def has_trigger(self, name: str, *, definition_contains: str | None = None) -> bool:
        return name in self._triggers

    def has_function(self, name: str) -> bool:
        return name in self._functions

    def has_type(self, name: str) -> bool:
        return False

    def has_enum_label(self, type_name: str, label: str) -> bool:
        return False

    def has_setting(self, key: str) -> bool:
        return False

    def has_row(self, sql: str, params=None) -> bool:
        return False


def governance_facts_with(
    *,
    constraints: frozenset[str] = frozenset(),
    indexes: frozenset[str] = frozenset(),
    triggers: frozenset[str] = frozenset(),
    functions: frozenset[str] = frozenset(),
):
    """The governance-era detection facts for a database holding only the named objects."""
    from app.db.schema_detect import governance

    catalog = _NamedObjectsCatalog(
        constraints=constraints, indexes=indexes, triggers=triggers, functions=functions
    )
    return governance.probe(catalog, [])


def assert_sql_creates_what_the_table_declares(sql: str, table: Table) -> None:
    """Assert a revision's SQL creates the table, every index, named constraint and column.

    Compared on the SQL with its spaces and newlines removed for the statements and verbatim
    for the names, so a reformatted statement still matches and a renamed column does not.
    """
    flat = sql.replace(" ", "").replace("\n", "")
    wanted: list[tuple[str, str]] = [
        (f"CREATETABLEIFNOTEXISTS{table.name}", flat),
        *((f"INDEXIFNOTEXISTS{index.name}", flat) for index in table.indexes),
        *((str(c.name), sql) for c in table.constraints if c.name),
        *((column.name, sql) for column in table.columns),
    ]
    assert [name for name, text_ in wanted if name not in text_] == []


def assert_foreign_keys_lead_an_index(table: Table) -> None:
    """Assert every foreign key column of *table* leads an index or a unique constraint.

    A cascade from a parent must not scan the table (rules/database.md). The table must have
    foreign keys, so a model that lost them cannot pass vacuously.
    """
    led = {list(index.columns)[0].name for index in table.indexes if len(index.columns)}
    for constraint in table.constraints:
        columns = list(getattr(constraint, "columns", []))
        if columns and constraint.__class__.__name__ == "UniqueConstraint":
            led.add(columns[0].name)
    led |= {c.name for c in table.columns if c.unique}
    foreign = {fk.parent.name for fk in table.foreign_keys}
    assert foreign, f"control: {table.name} has foreign keys"
    assert foreign <= led, f"{table.name}: no leading index on {sorted(foreign - led)}"


def load_revision_module(revision: str) -> ModuleType:
    """Import an alembic revision file by id, to read its ``UPGRADE_SQL`` and friends."""
    spec = importlib.util.spec_from_file_location(revision, _VERSIONS / f"{revision}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def assert_follows_with_single_head(revision: str, down_revision: str) -> None:
    """Assert *revision* sits directly after *down_revision* and the chain has one head."""
    from alembic.script import ScriptDirectory

    from app.db.migrations import get_alembic_config

    config = get_alembic_config()
    config.set_main_option("script_location", str(_VERSIONS.parent))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_revision(revision).down_revision == down_revision
    assert len(set(scripts.get_heads())) == 1


@contextmanager
def scratch_connection(prefix: str) -> Iterator[Connection]:
    """A transactional connection to a private throwaway database.

    Lets a revision's real SQL run without touching the shared test database. The DDL
    runs on the database's own connections, which locks nothing any other worker uses, so
    the test takes no DDL lock (``test_ddl_marker_discipline`` knows this helper).
    """
    from app.core.config import settings

    name = f"{prefix}_{uuid.uuid4().hex[:10]}_test"
    url = make_url(settings.DATABASE_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    scratch = create_engine(url.set(database=name))
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        with scratch.begin() as conn:
            yield conn
    finally:
        scratch.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def assert_detected_below_without_column(
    ddl_session, revision: str, floor_revision: str, table: str, column: str
) -> None:
    """Drop ``column`` and the ladder must stop matching ``revision``.

    Asserted as a band (at or after ``floor_revision``, strictly before ``revision``) because
    an exact ``==`` on a lower revision goes red or vacuous the next time the ladder changes.
    The drop is rolled back in ``finally``: it mutates the cloned schema this session owns.
    """
    from sqlalchemy import inspect

    from app.db.migrations import _detect_schema_version

    conn = ddl_session.connection()
    try:
        conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        ddl_session.rollback()

    assert detected is not None, "the ladder matched no revision at all"
    order = _chain_order()
    assert order.index(floor_revision) <= order.index(detected) < order.index(revision)


def assert_upgrade_rerun_is_noop(ddl_session, revision: str, table: str, column: str) -> None:
    """Run the revision's ``UPGRADE_SQL`` twice and still find exactly one ``column``."""
    module = load_revision_module(revision)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))
        assert (
            conn.execute(
                text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_name = :t AND column_name = :c"
                ),
                {"t": table, "c": column},
            ).scalar()
            == 1
        )
    finally:
        ddl_session.rollback()


def assert_downgrade_round_trip(ddl_session, revision: str, table: str, column: str) -> None:
    """Execute ``DOWNGRADE_SQL`` (twice: idempotent) and then restore ``column`` with the upgrade."""
    from sqlalchemy import inspect

    module = load_revision_module(revision)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        conn.execute(text(module.DOWNGRADE_SQL))
        assert column not in {c["name"] for c in inspect(conn).get_columns(table)}

        conn.execute(text(module.UPGRADE_SQL))
        assert column in {c["name"] for c in inspect(conn).get_columns(table)}
    finally:
        ddl_session.rollback()


def assert_orm_column_is_nullable_like_the_database(db_session, table: str, column: str) -> None:
    """The half ``test_schema_drift.py`` cannot see: it compares names, not nullability.

    The column must exist, the ORM must agree with the database about NULL, and the database
    column must be nullable (a pre-existing row has to be able to say nothing at all).
    """
    from sqlalchemy import inspect

    from app.db.base import Base

    live = {c["name"]: c["nullable"] for c in inspect(db_session.connection()).get_columns(table)}
    model = Base.metadata.tables[table]
    assert column in live, "the column is not in the database"
    assert model.columns[column].nullable == live[column]
    assert live[column] is True, "a pre-existing row must be able to say nothing at all"


def assert_table_downgrade_and_upgrade_are_idempotent(
    ddl_session, revision: str, table: str
) -> None:
    """Execute ``DOWNGRADE_SQL`` and ``UPGRADE_SQL`` twice each; the table goes and comes back."""
    from sqlalchemy import inspect

    module = load_revision_module(revision)
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        conn.execute(text(module.DOWNGRADE_SQL))
        assert table not in inspect(conn).get_table_names()

        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))
        assert table in inspect(conn).get_table_names()
    finally:
        ddl_session.rollback()
