"""The trigram indexes of the substring searches: their DDL, their declarations, their guard.

No database: the statements are compared as text, the models by their metadata, the builder's
extension guard against a recording connection, and the ``LIKE`` escaping by compiling the
predicates for PostgreSQL. The plans that prove each search reads its index are in
``test_trigram_query_plans.py``.
"""

from __future__ import annotations

import inspect
from typing import Any
from typing import cast

import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql

from app.db import concurrent_indexes
from app.db import migrations
from app.db import trigram_indexes as ti
from app.models.media import MediaFile
from app.models.user import User
from app.services.accounts.user_queries import user_text_matches
from app.services.files.admin_file_search import title_or_filename_matches
from tests.unit.support._migration_detection import load_revision_module

pytestmark = pytest.mark.unit

SPECS = {
    ti.MEDIA_FILE_FILENAME_TRGM: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_filename_trgm ON media_file "
        "USING gin (filename gin_trgm_ops)",
    ),
    ti.MEDIA_FILE_TITLE_TRGM: (
        MediaFile,
        "CREATE INDEX CONCURRENTLY ix_media_file_title_trgm ON media_file "
        "USING gin (title gin_trgm_ops)",
    ),
    ti.USER_EMAIL_TRGM: (
        User,
        'CREATE INDEX CONCURRENTLY ix_user_email_trgm ON "user" USING gin (email gin_trgm_ops)',
    ),
    ti.USER_FULL_NAME_TRGM: (
        User,
        'CREATE INDEX CONCURRENTLY ix_user_full_name_trgm ON "user" '
        "USING gin (full_name gin_trgm_ops)",
    ),
}


@pytest.mark.parametrize("spec", list(SPECS), ids=lambda s: s.name)
def test_each_index_has_its_ddl_and_the_model_declares_the_same_index(spec):
    model, sql = SPECS[spec]
    assert spec.create_sql() == sql
    declared = {i.name: i for i in cast(Table, model.__table__).indexes}[spec.name]
    column = spec.columns[0].split()[0]
    assert [c.name for c in declared.columns] == [column]
    assert declared.dialect_options["postgresql"]["using"] == "gin"
    assert declared.dialect_options["postgresql"]["ops"] == {column: "gin_trgm_ops"}
    assert not declared.unique


def test_every_trigram_index_needs_the_extension_and_is_built_by_the_runner():
    assert set(ti.TRIGRAM_INDEXES) == set(SPECS)
    assert {s.requires_extension for s in ti.TRIGRAM_INDEXES} == {ti.EXTENSION}
    source = inspect.getsource(migrations._retry_concurrent_indexes)
    for name in ("MEDIA_FILE_TRIGRAM_INDEXES", "USER_TRIGRAM_INDEXES"):
        assert name in source, name


def test_the_revision_names_what_the_module_builds_and_the_probe_names_the_extension():
    module = load_revision_module("v500_add_pg_trgm_extension")
    assert module.EXTENSION == ti.EXTENSION
    assert set(module.TRIGRAM_INDEX_NAMES) == {s.name for s in ti.TRIGRAM_INDEXES}
    from app.db.schema_detect import privacy_rights

    assert "show_trgm" in inspect.getsource(privacy_rights.probe)


# --- the build waits for the extension -------------------------------------------------------


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar(self) -> Any:
        return self._value

    def __iter__(self):
        return iter(())


class _RecordingConnection:
    """The slice of an AUTOCOMMIT ``Connection`` the builder uses, over a database that holds
    no index and either has the extension or not."""

    def __init__(self, *, extension: bool) -> None:
        self.extension = extension
        self.statements: list[str] = []

    def get_execution_options(self) -> dict[str, str]:
        return {"isolation_level": "AUTOCOMMIT"}

    def execute(self, statement: Any, params: Any = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        return _Result(self.extension if "pg_extension" in sql else None)


@pytest.mark.parametrize(
    ("extension", "outcome"), [(True, "built"), (False, "skipped")], ids=["installed", "missing"]
)
def test_an_index_that_needs_an_extension_is_built_only_where_it_is_installed(extension, outcome):
    conn = _RecordingConnection(extension=extension)
    result = concurrent_indexes.ensure_concurrently(cast(Any, conn), [ti.USER_EMAIL_TRGM])
    assert result == {"ix_user_email_trgm": outcome}
    built = any(s.startswith("CREATE INDEX CONCURRENTLY") for s in conn.statements)
    assert built is extension


def test_an_index_without_an_extension_never_asks_for_one():
    conn = _RecordingConnection(extension=False)
    plain = concurrent_indexes.IndexSpec("ix_plain", "user", ("id",))
    assert concurrent_indexes.ensure_concurrently(cast(Any, conn), [plain]) == {"ix_plain": "built"}
    assert not any("pg_extension" in s for s in conn.statements)


# --- LIKE wildcards in what a person types are literal ---------------------------------------


@pytest.mark.parametrize(
    "predicate", [user_text_matches, title_or_filename_matches], ids=["users", "files"]
)
@pytest.mark.parametrize(
    ("typed", "pattern"),
    [
        ("50%", "%50\\%%"),
        ("a_b", "%a\\_b%"),
        ("back\\slash", "%back\\\\slash%"),
        ("plain", "%plain%"),
    ],
)
def test_percent_underscore_and_backslash_in_a_search_term_are_escaped(predicate, typed, pattern):
    compiled = predicate(typed).compile(dialect=postgresql.dialect())
    assert set(compiled.params.values()) == {pattern}
    sql = str(compiled)
    assert sql.count("ILIKE") == 2 and sql.count("ESCAPE '\\\\'") == 2
    assert "lower(" not in sql.lower(), "a lowered column cannot use a trigram index"
