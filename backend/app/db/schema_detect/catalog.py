"""What schema detection may ask a database, and the Postgres implementation of it.

Every probe in ``schema_detect`` is a question to a :class:`Catalog`. Tables and columns are
answered from SQLAlchemy's reflection (``sqlalchemy.inspect(conn)``, whose
``get_multi_columns`` reads every table of the connection's default schema in one query and
caches the result on the Inspector). Objects the Inspector does not cover, looked up by name
(index, constraint, trigger, function, type, enum label), and the two data markers each cost
one query with bound parameters.

Scope: structure questions (``has_column`` and friends) see the connection's default schema
only; name lookups see the whole database, as ``pg_indexes``/``pg_constraint`` always did.

No question raises for a missing table, because detection runs against databases of every age:
``has_column`` on a table that does not exist is simply False. The row questions
(``has_row``, ``has_setting``) read user tables, which Postgres refuses when the table is
absent, so their callers check the table list first.

Docs: https://docs.sqlalchemy.org/en/20/core/reflection.html (``Inspector.get_multi_columns``)
and https://www.postgresql.org/docs/current/catalogs.html.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING
from typing import Any
from typing import Protocol

from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import column
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import inspect
from sqlalchemy import select
from sqlalchemy import table
from sqlalchemy import text
from sqlalchemy import types as sqltypes

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection
    from sqlalchemy.sql.type_api import TypeEngine


class Catalog(Protocol):
    """The questions a schema-detection probe can ask."""

    def has_column(self, table: str, column: str) -> bool:
        """Whether *table* has *column* (False when the table does not exist)."""
        ...

    def has_varchar_column(self, table: str, column: str) -> bool:
        """Whether *column* exists and is ``character varying`` (a native enum is not)."""
        ...

    def has_non_native_uuid_column(self) -> bool:
        """Whether any column named ``uuid`` is still stored as something other than ``uuid``."""
        ...

    def has_index(self, name: str, *, table: str | None = None) -> bool:
        """Whether an index called *name* exists (on *table*, when given)."""
        ...

    def has_constraint(
        self,
        name: str,
        *,
        definition_contains: str | None = None,
        on_delete_set_null: bool = False,
    ) -> bool:
        """Whether a constraint called *name* exists, optionally narrowed.

        Args:
            name: Constraint name.
            definition_contains: Text its ``pg_get_constraintdef`` must contain.
            on_delete_set_null: Require a foreign key whose delete rule is ``SET NULL``.
        """
        ...

    def has_set_null_foreign_key(self, table: str, referenced: str) -> bool:
        """Whether *table* has a foreign key to *referenced* with ``ON DELETE SET NULL``."""
        ...

    def has_trigger(self, name: str, *, definition_contains: str | None = None) -> bool:
        """Whether a user trigger called *name* exists, optionally containing a text."""
        ...

    def has_function(self, name: str) -> bool:
        """Whether a function called *name* exists."""
        ...

    def has_type(self, name: str) -> bool:
        """Whether a type called *name* exists."""
        ...

    def has_enum_label(self, type_name: str, label: str) -> bool:
        """Whether the enum type *type_name* has the value *label*."""
        ...

    def has_setting(self, key: str) -> bool:
        """Whether ``system_settings`` holds a row for *key*."""
        ...

    def has_row(self, sql: str, params: Mapping[str, Any] | None = None) -> bool:
        """Run a revision's own ``SELECT EXISTS(...)`` data marker and return its answer."""
        ...


_pg_indexes = table("pg_indexes", column("indexname"), column("tablename"))
_pg_constraint = table(
    "pg_constraint",
    column("oid"),
    column("conname"),
    column("conrelid"),
    column("confrelid"),
    column("contype"),
    column("confdeltype"),
)
_pg_class = table("pg_class", column("oid"), column("relname"))
_pg_trigger = table("pg_trigger", column("tgname"), column("oid"), column("tgisinternal"))
_pg_proc = table("pg_proc", column("proname"))
_pg_type = table("pg_type", column("oid"), column("typname"))
_pg_enum = table("pg_enum", column("enumtypid"), column("enumlabel"))
_system_settings = table("system_settings", column("key"))

#: ``pg_constraint.confdeltype`` and ``contype`` codes used below.
_ON_DELETE_SET_NULL = "n"
_FOREIGN_KEY = "f"


class PgCatalog:
    """:class:`Catalog` over one live Postgres connection."""

    def __init__(self, conn: Connection) -> None:
        """Read the catalog through ``conn``."""
        self._conn = conn
        self._column_types: dict[str, dict[str, TypeEngine[Any]]] | None = None

    def _columns(self) -> dict[str, dict[str, TypeEngine[Any]]]:
        if self._column_types is None:
            reflected = inspect(self._conn).get_multi_columns()
            self._column_types = {
                name: {col["name"]: col["type"] for col in cols}
                for (_schema, name), cols in reflected.items()
            }
        return self._column_types

    def _any(self, query: Select[Any]) -> bool:
        return bool(self._conn.execute(select(exists(query))).scalar())

    def has_column(self, table: str, column: str) -> bool:
        """Whether ``table`` has ``column``."""
        return column in self._columns().get(table, {})

    def has_varchar_column(self, table: str, column: str) -> bool:
        """Whether ``column`` of ``table`` is a varchar column."""
        found = self._columns().get(table, {}).get(column)
        return isinstance(found, sqltypes.VARCHAR)

    def has_non_native_uuid_column(self) -> bool:
        """Whether any column is a UUID stored in a non-native type."""
        return any(
            not isinstance(columns["uuid"], sqltypes.UUID)
            for columns in self._columns().values()
            if "uuid" in columns
        )

    def has_index(self, name: str, *, table: str | None = None) -> bool:
        """Whether an index named ``name`` exists, optionally on ``table``."""
        query = select(1).where(_pg_indexes.c.indexname == name)
        if table is not None:
            query = query.where(_pg_indexes.c.tablename == table)
        return self._any(query)

    def has_constraint(
        self,
        name: str,
        *,
        definition_contains: str | None = None,
        on_delete_set_null: bool = False,
    ) -> bool:
        """Whether a constraint named ``name`` exists, optionally matching further conditions."""
        query = select(1).where(_pg_constraint.c.conname == name)
        if definition_contains is not None:
            definition = func.pg_get_constraintdef(_pg_constraint.c.oid)
            query = query.where(definition.contains(definition_contains, autoescape=True))
        if on_delete_set_null:
            query = query.where(_pg_constraint.c.confdeltype == _ON_DELETE_SET_NULL)
        return self._any(query)

    def has_set_null_foreign_key(self, table: str, referenced: str) -> bool:
        """Whether ``table`` has a foreign key to ``referenced`` that sets null on delete."""
        owner = _pg_class.alias("owner")
        target = _pg_class.alias("target")
        query = select(1).where(
            and_(
                _pg_constraint.c.contype == _FOREIGN_KEY,
                _pg_constraint.c.confdeltype == _ON_DELETE_SET_NULL,
                _pg_constraint.c.conrelid == owner.c.oid,
                _pg_constraint.c.confrelid == target.c.oid,
                owner.c.relname == table,
                target.c.relname == referenced,
            )
        )
        return self._any(query)

    def has_trigger(self, name: str, *, definition_contains: str | None = None) -> bool:
        """Whether a user trigger named ``name`` exists."""
        query = select(1).where(_pg_trigger.c.tgname == name, ~_pg_trigger.c.tgisinternal)
        if definition_contains is not None:
            definition = func.pg_get_triggerdef(_pg_trigger.c.oid)
            query = query.where(definition.contains(definition_contains, autoescape=True))
        return self._any(query)

    def has_function(self, name: str) -> bool:
        """Whether a function named ``name`` exists."""
        return self._any(select(1).where(_pg_proc.c.proname == name))

    def has_type(self, name: str) -> bool:
        """Whether a type named ``name`` exists."""
        return self._any(select(1).where(_pg_type.c.typname == name))

    def has_enum_label(self, type_name: str, label: str) -> bool:
        """Whether enum ``type_name`` has ``label``."""
        return self._any(
            select(1).where(
                _pg_enum.c.enumtypid == _pg_type.c.oid,
                _pg_type.c.typname == type_name,
                _pg_enum.c.enumlabel == label,
            )
        )

    def has_setting(self, key: str) -> bool:
        """Whether the system setting ``key`` exists."""
        return self._any(select(1).where(_system_settings.c.key == key))

    def has_row(self, sql: str, params: Mapping[str, Any] | None = None) -> bool:
        """Whether the query ``sql`` returns a truthy first value."""
        return bool(self._conn.execute(text(sql), dict(params or {})).scalar())
