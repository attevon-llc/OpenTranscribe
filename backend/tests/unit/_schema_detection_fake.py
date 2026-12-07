"""A fake schema catalog for ``detect_version()``: a schema as a set of markers.

The ladder only asks the typed questions of ``schema_detect.catalog.Catalog`` (plus the
data-only revisions' own ``DETECT_SQL``), so a schema can be modelled as tables plus markers
(columns, indexes, constraints, a trigger, settings rows, data rows). :class:`FakeCatalog`
implements that same interface straight from the markers and records every question in
``schema.calls``. A data question it does not know raises :class:`UnknownProbeError` rather
than answering False, and one against a table the schema lacks raises
:class:`MissingTableError`, as Postgres would.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any

from app.db.schema_detect.auth_identity import LEGACY_OIDC_CONFIG_KEYS_SQL
from app.db.schema_detect.ladder import detect_version

_VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"

Marker = tuple[str, ...]

#: The data-only revisions whose arm keys on the ABSENCE of rows; the fake recognises their
#: probe by the revision's own ``DETECT_SQL`` and needs these tables, as the real query does.
DATA_REVISIONS = {
    "v434_reset_unusable_pyannote_source": {
        "user_setting",
        "user_diarization_settings",
        "user_asr_settings",
    },
    "v436_lite_local_speaker_detection_to_automatic": {"user_setting", "user_asr_settings"},
    "v439_infer_legacy_voiceprint_suggestion_source": {
        "speaker",
        "speaker_profile",
        "speaker_match",
    },
    "v483_drop_speaker_count_inputs": {"user_setting"},
}


#: Columns a data-only revision's own ``DETECT_SQL`` reads that a database can lack while it
#: still has the tables (v439 reads ``speaker.suggestion_source``, added by v091 long after
#: ``speaker`` was created). Postgres raises ``UndefinedColumn`` there, so the fake does too.
#: v434 and v436 read only columns created with their tables (v270, v355, baseline).
DATA_COLUMNS = {
    "v439_infer_legacy_voiceprint_suggestion_source": {("speaker", "suggestion_source")},
}


def _norm(sql: str) -> str:
    return " ".join(sql.split())


def detect_sql(revision: str) -> str:
    spec = importlib.util.spec_from_file_location(revision, _VERSIONS / f"{revision}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return _norm(module.DETECT_SQL)


_DATA_SQL = {detect_sql(revision): revision for revision in DATA_REVISIONS}


class UnknownProbeError(AssertionError):
    """The ladder asked something this fake does not model."""


class MissingColumnError(AssertionError):
    """The ladder queried a column the schema does not have (Postgres would raise)."""


class MissingTableError(AssertionError):
    """The ladder queried a table the schema does not have (Postgres would raise)."""


#: A question the fake recorded: the catalog method and its arguments.
Call = tuple[Any, ...]


@dataclass
class FakeSchema:
    """A schema as a set of markers; ``tables`` is what the runner would have listed."""

    tables: set[str] = field(default_factory=lambda: {"user"})
    markers: set[Marker] = field(default_factory=set)
    calls: list[Call] = field(default_factory=list)

    def require(self, needed: set[str]) -> None:
        missing = needed - self.tables
        if missing:
            raise MissingTableError(f"query against missing tables {sorted(missing)}")


class FakeCatalog:
    """The ``Catalog`` interface answered from a :class:`FakeSchema`'s markers."""

    def __init__(self, schema: FakeSchema) -> None:
        self.schema = schema

    def _ask(self, *call: Any) -> None:
        self.schema.calls.append(call)

    def has_column(self, table: str, column: str) -> bool:
        self._ask("has_column", table, column)
        return ("column", table, column) in self.schema.markers

    def has_varchar_column(self, table: str, column: str) -> bool:
        self._ask("has_varchar_column", table, column)
        return ("column_type", table, column, "character varying") in self.schema.markers

    def has_non_native_uuid_column(self) -> bool:
        self._ask("has_non_native_uuid_column")
        return ("legacy_varchar_uuid",) in self.schema.markers

    def has_index(self, name: str, *, table: str | None = None) -> bool:
        self._ask("has_index", name, table)
        return ("index", name) in self.schema.markers

    def has_constraint(
        self,
        name: str,
        *,
        definition_contains: str | None = None,
        on_delete_set_null: bool = False,
    ) -> bool:
        self._ask("has_constraint", name, definition_contains, on_delete_set_null)
        if definition_contains is not None:
            return ("constraint_def", name, definition_contains) in self.schema.markers
        if on_delete_set_null:
            return ("constraint_set_null", name) in self.schema.markers
        return ("constraint", name) in self.schema.markers

    def has_set_null_foreign_key(self, table: str, referenced: str) -> bool:
        self._ask("has_set_null_foreign_key", table, referenced)
        return ("fk_set_null", table, referenced) in self.schema.markers

    def has_trigger(self, name: str, *, definition_contains: str | None = None) -> bool:
        self._ask("has_trigger", name, definition_contains)
        if definition_contains is not None:
            return ("trigger_def", name, definition_contains) in self.schema.markers
        return ("trigger", name) in self.schema.markers

    def has_function(self, name: str) -> bool:
        self._ask("has_function", name)
        return ("proc", name) in self.schema.markers

    def has_type(self, name: str) -> bool:
        self._ask("has_type", name)
        return ("pg_type", name) in self.schema.markers

    def has_enum_label(self, type_name: str, label: str) -> bool:
        self._ask("has_enum_label", type_name, label)
        return ("enum_label", type_name, label) in self.schema.markers

    def has_setting(self, key: str) -> bool:
        self._ask("has_setting", key)
        self.schema.require({"system_settings"})
        return ("setting", key) in self.schema.markers

    def has_row(self, sql: str, params: Mapping[str, Any] | None = None) -> bool:
        sql = _norm(sql)
        self._ask("has_row", sql)
        if sql in _DATA_SQL:
            revision = _DATA_SQL[sql]
            self.schema.require(DATA_REVISIONS[revision])
            for table, column in sorted(DATA_COLUMNS.get(revision, ())):
                if ("column", table, column) not in self.schema.markers:
                    raise MissingColumnError(f"column {table}.{column} does not exist")
            return ("data", revision) in self.schema.markers
        if sql == _norm(LEGACY_OIDC_CONFIG_KEYS_SQL):
            self.schema.require({"auth_config", "auth_config_audit"})
            return ("legacy_oidc_config_keys",) in self.schema.markers
        raise UnknownProbeError(f"unclassified data probe: {sql}")


def detect(schema: FakeSchema) -> str | None:
    """Run the real ladder against *schema*."""
    return detect_version(FakeCatalog(schema), sorted(schema.tables))


def col(table: str, column: str) -> Marker:
    return ("column", table, column)


def state(tables: Iterable[str] = (), markers: Iterable[Marker] = ()) -> FakeSchema:
    """``user`` plus the given tables and markers."""
    return FakeSchema(tables={"user", *tables}, markers=set(markers))
