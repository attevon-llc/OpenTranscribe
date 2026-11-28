"""``PgCatalog``: the structure questions on reflection, the name lookups as bound SQL.

The Inspector half (``has_column``, ``has_varchar_column``, ``has_non_native_uuid_column``) is
dialect-neutral, so it runs here against SQLite with an attached second schema; that is how
the default-schema scoping and the missing-table answer are pinned without Postgres. The
``pg_catalog`` half is compiled for the PostgreSQL dialect and checked for its text and its
bound parameters. Both halves run against a real server in
``tests/integration/test_schema_catalog_postgres.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection
from sqlalchemy.engine.reflection import Inspector

from app.db.schema_detect.catalog import PgCatalog


@pytest.fixture
def conn():
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS other")
        connection.exec_driver_sql(
            'CREATE TABLE "user" (id INTEGER, uuid VARCHAR(36), status VARCHAR(50), note TEXT)'
        )
        connection.exec_driver_sql("CREATE TABLE other.elsewhere (id INTEGER, flag INTEGER)")
        yield connection
    engine.dispose()


def test_a_column_is_found_in_the_default_schema(conn):
    catalog = PgCatalog(conn)
    assert catalog.has_column("user", "status")
    assert not catalog.has_column("user", "no_such_column")


def test_a_missing_table_answers_false_instead_of_raising(conn):
    assert not PgCatalog(conn).has_column("never_created", "id")
    assert not PgCatalog(conn).has_varchar_column("never_created", "id")


def test_a_table_of_another_schema_is_invisible(conn):
    """Structure is read from the default schema only; an attached one does not count."""
    assert not PgCatalog(conn).has_column("elsewhere", "flag")


def test_varchar_is_told_apart_from_text_and_from_integer(conn):
    catalog = PgCatalog(conn)
    assert catalog.has_varchar_column("user", "status")
    assert not catalog.has_varchar_column("user", "note")
    assert not catalog.has_varchar_column("user", "id")
    assert not catalog.has_varchar_column("user", "no_such_column")


def test_a_uuid_column_stored_as_varchar_is_reported(conn):
    assert PgCatalog(conn).has_non_native_uuid_column()


def test_no_uuid_column_at_all_is_not_a_legacy_one(conn):
    conn.exec_driver_sql('ALTER TABLE "user" DROP COLUMN uuid')
    assert not PgCatalog(conn).has_non_native_uuid_column()


def test_the_database_is_reflected_once_per_catalog(conn, monkeypatch):
    reads: list[int] = []
    original = Inspector.get_multi_columns

    def counting(self, *args, **kwargs):
        reads.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Inspector, "get_multi_columns", counting)
    catalog = PgCatalog(conn)
    for _ in range(5):
        catalog.has_column("user", "status")
    catalog.has_varchar_column("user", "status")
    catalog.has_non_native_uuid_column()
    assert len(reads) == 1


class _True:
    def scalar(self) -> bool:
        return True


class _Recorder(Connection):
    """A real ``Connection`` type that never connects: it keeps what it is asked, answers True.

    ``execute`` is the only method the name lookups call, hence the stand-in result.
    """

    def __init__(self) -> None:
        self.statements: list[tuple[str, dict[str, object]]] = []

    def execute(
        self, statement: Any, parameters: Any = None, *, execution_options: Any = None
    ) -> Any:
        compiled = statement.compile(dialect=postgresql.dialect())
        self.statements.append((" ".join(str(compiled).split()), dict(compiled.params)))
        return _True()


def _ask(method: str, *args: Any, **kwargs: Any) -> tuple[str, dict[str, object]]:
    recorder = _Recorder()
    assert getattr(PgCatalog(recorder), method)(*args, **kwargs) is True
    assert len(recorder.statements) == 1, "one query per lookup"
    return recorder.statements[0]


def test_an_index_is_looked_up_by_bound_name_and_optional_table():
    sql, params = _ask("has_index", "ix_one")
    assert sql == (
        "SELECT EXISTS (SELECT 1 FROM pg_indexes WHERE pg_indexes.indexname = %(indexname_1)s) "
        "AS anon_1"
    )
    assert params == {"indexname_1": "ix_one"}
    sql, params = _ask("has_index", "ix_one", table="t")
    assert "pg_indexes.tablename = %(tablename_1)s" in sql
    assert params == {"indexname_1": "ix_one", "tablename_1": "t"}


def test_a_constraint_can_be_narrowed_by_definition_text_or_by_delete_rule():
    plain, _ = _ask("has_constraint", "ck_one")
    assert "pg_get_constraintdef" not in plain
    assert "confdeltype" not in plain
    sql, params = _ask("has_constraint", "ck_one", definition_contains="saml")
    assert "pg_get_constraintdef(pg_constraint.oid) LIKE" in sql
    assert params["pg_get_constraintdef_1"] == "saml"
    sql, params = _ask("has_constraint", "fk_one", on_delete_set_null=True)
    assert "pg_constraint.confdeltype = %(confdeltype_1)s" in sql
    assert params["confdeltype_1"] == "n"


def test_a_foreign_key_is_found_by_table_names_with_the_set_null_rule():
    sql, params = _ask("has_set_null_foreign_key", "legal_acceptance", "user")
    assert "pg_class AS owner" in sql
    assert "pg_class AS target" in sql
    assert params == {
        "contype_1": "f",
        "confdeltype_1": "n",
        "relname_1": "legal_acceptance",
        "relname_2": "user",
    }


def test_a_trigger_is_a_user_trigger_and_can_be_narrowed_by_definition():
    sql, params = _ask("has_trigger", "trg_one")
    assert "NOT pg_trigger.tgisinternal" in sql
    assert params == {"tgname_1": "trg_one"}
    sql, params = _ask("has_trigger", "trg_one", definition_contains="index_checked_at")
    assert "pg_get_triggerdef(pg_trigger.oid) LIKE" in sql
    assert "ESCAPE '/'" in sql
    assert params["pg_get_triggerdef_1"] == "index/_checked/_at", "an underscore is not a wildcard"


def test_functions_types_and_enum_labels_are_bound_lookups():
    assert _ask("has_function", "audit_prune")[1] == {"proname_1": "audit_prune"}
    assert _ask("has_type", "filestatus")[1] == {"typname_1": "filestatus"}
    sql, params = _ask("has_enum_label", "filestatus", "queued")
    assert "pg_enum.enumtypid = pg_type.oid" in sql
    assert params == {"typname_1": "filestatus", "enumlabel_1": "queued"}


def test_a_setting_is_a_bound_lookup_in_system_settings():
    sql, params = _ask("has_setting", "ai.summary_enabled")
    assert "FROM system_settings WHERE system_settings.key = %(key_1)s" in sql
    assert params == {"key_1": "ai.summary_enabled"}


@pytest.mark.parametrize(
    "method_args",
    [
        ("has_index", ("x'; DROP TABLE t; --",)),
        ("has_constraint", ("x'; DROP TABLE t; --",)),
        ("has_trigger", ("x'; DROP TABLE t; --",)),
        ("has_function", ("x'; DROP TABLE t; --",)),
        ("has_type", ("x'; DROP TABLE t; --",)),
        ("has_setting", ("x'; DROP TABLE t; --",)),
    ],
)
def test_a_name_never_reaches_the_sql_text(method_args):
    method, args = method_args
    sql, params = _ask(method, *args)
    assert "DROP" not in sql
    assert args[0] in params.values()
