"""The builder's column lists match the live models, so a migration cannot silently break it (plan 7.1)."""

from __future__ import annotations

import app.models  # noqa: F401  (registers every table on the metadata)
from app.db.base import Base
from app.scripts.scale_dataset.clean_queries import _RUN_TABLES
from app.scripts.scale_dataset.tables import COPY_COLUMNS
from app.scripts.scale_dataset.tables import FK_ORDER
from app.scripts.scale_dataset.tables import SEED_FILE_COLUMNS


def test_every_written_column_exists_on_its_table() -> None:
    unknown = {
        t: set(cols) - {c.name for c in Base.metadata.tables[t].columns}
        for t, cols in COPY_COLUMNS.items()
    }
    assert {t: u for t, u in unknown.items() if u} == {}
    assert all(len(set(cols)) == len(cols) for cols in COPY_COLUMNS.values()) and COPY_COLUMNS


def test_every_required_column_without_a_server_default_is_written() -> None:
    # COPY bypasses the ORM, so a Python-side default (uuid, created_at) is not applied: only a
    # server default (or an explicit value) fills a NOT NULL column.
    missing = {
        table: {
            c.name
            for c in Base.metadata.tables[table].columns
            if not c.nullable and c.server_default is None and c.name != "id"
        }
        - set(cols)
        for table, cols in COPY_COLUMNS.items()
    }
    assert {t: m for t, m in missing.items() if m} == {}
    assert len(missing) == len(COPY_COLUMNS) > 0


def test_seed_file_columns_are_media_file_columns() -> None:
    real = {c.name for c in Base.metadata.tables["media_file"].columns}
    assert set(SEED_FILE_COLUMNS) <= real
    assert set(SEED_FILE_COLUMNS) <= set(COPY_COLUMNS["media_file"]) | {"filename", "title"}


def test_parents_are_written_before_their_children() -> None:
    position = {t: i for i, t in enumerate(FK_ORDER)}
    assert set(position) == set(COPY_COLUMNS)
    for table in FK_ORDER:
        for col in Base.metadata.tables[table].columns:
            if col.name not in COPY_COLUMNS[table]:
                continue  # a nullable reference the builder leaves empty
            for fk in col.foreign_keys:
                parent = fk.column.table.name
                if parent in position and parent != table:
                    assert position[parent] < position[table], (parent, table)


def test_clean_deletes_every_child_before_its_parent() -> None:
    order = [t for t, _ in _RUN_TABLES]
    position = {t: i for i, t in enumerate(order)}
    pairs = [
        (table, fk.column.table.name)
        for table in order
        for col in Base.metadata.tables[table].columns
        for fk in col.foreign_keys
        if fk.column.table.name in position and fk.column.table.name != table
    ]
    assert pairs  # the run tables do reference each other
    assert [(c, p) for c, p in pairs if position[c] > position[p]] == []
