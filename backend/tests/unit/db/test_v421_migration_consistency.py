"""v421 migration + detection-arm consistency (``media_file.playback_path``).

Like ``v386``-``v420``, this suite **executes** the revision's SQL rather than grepping its
source, and executes it twice, because the startup runner stamps untracked databases by
schema fingerprint and therefore re-runs a revision over its own partial output.

``v421_add_media_playback_path`` adds one nullable ``VARCHAR`` to ``media_file``: the object
key of a browser-playable rendition, for originals no browser decodes (AIFF, WMA, AVI, ...).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy import text

#: The tests that execute ALTER/DROP/CREATE run on `ddl_session`, this module's clone of the
#: migrated template (`tests/fixtures/db_template.py`): they lock nothing any other worker uses,
#: so they carry no `ddl_exclusive`. The read-only tests use the shared `db_session`.
#: `tests/unit/db/test_ddl_marker_discipline.py` enforces both directions.

REVISION = "v421_add_media_playback_path"
_REVISION_PATH = Path(__file__).resolve().parents[3] / "alembic" / "versions" / f"{REVISION}.py"
_COLUMN = "playback_path"
_TABLE = "media_file"


def _revision_module():
    """Load the revision by path — ``alembic/`` is not an importable package (see v374)."""
    spec = importlib.util.spec_from_file_location(REVISION, _REVISION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_v421_revision_chain():
    from alembic.script import ScriptDirectory

    from app.db.migrations import get_alembic_config

    config = get_alembic_config()
    # alembic.ini's script_location is cwd-relative; pin it for the test runner.
    backend_dir = Path(__file__).resolve().parents[3]
    config.set_main_option("script_location", str(backend_dir / "alembic"))

    scripts = ScriptDirectory.from_config(config)
    rev = scripts.get_revision(REVISION)
    heads = set(scripts.get_heads())

    assert rev.down_revision == "v420_add_tag_organization_id"
    assert len(heads) == 1, "two heads mean two branches both claimed a revision number"
    # True while it is head, and still true once a later revision revises it.
    assert REVISION in heads or any(r.down_revision == REVISION for r in scripts.walk_revisions())


def test_v421_migration_is_vendor_neutral():
    """CI's seam guard greps core for the managed edition's vendor nouns."""
    source = _REVISION_PATH.read_text()
    for vendor_noun in ("cl" + "erk", "str" + "ipe"):
        assert vendor_noun not in source.lower()


def test_the_column_exists_and_is_nullable(db_session):
    """NULL is the meaning "play the original", so the column must accept it."""
    live = {c["name"]: c for c in inspect(db_session.connection()).get_columns(_TABLE)}
    assert _COLUMN in live, "media_file is missing playback_path"
    assert live[_COLUMN]["nullable"] is True


def test_the_orm_mirrors_the_column(db_session):
    """The half ``test_schema_drift.py`` cannot see: it compares names, not nullability."""
    from app.db.base import Base

    live = {c["name"]: c["nullable"] for c in inspect(db_session.connection()).get_columns(_TABLE)}
    model = Base.metadata.tables[_TABLE]
    assert _COLUMN in live, f"{_COLUMN} is not in the database"
    assert model.columns[_COLUMN].nullable == live[_COLUMN]


def test_detection_arm_returns_v421_or_later_on_current_schema(db_session):
    """Step 4 of the procedure in backend/app/db/CLAUDE.md — the step that gets skipped."""
    from tests.unit.support._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_detection_stamps_lower_without_the_marker(ddl_session):
    """Drop the marker column and the ladder must stop matching v421.

    Asserted as a *band* — at or after v420, strictly before v421 — because an exact
    ``==`` on a lower revision goes red or vacuous the next time the ladder changes.
    """
    from app.db.migrations import _detect_schema_version
    from tests.unit.support._migration_detection import _chain_order

    conn = ddl_session.connection()
    try:
        conn.execute(text(f"ALTER TABLE {_TABLE} DROP COLUMN {_COLUMN}"))
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        # finally, not a trailing call: this mutates the SHARED dev schema.
        ddl_session.rollback()

    assert detected is not None, "the ladder matched no revision at all"
    order = _chain_order()
    assert (
        order.index("v420_add_tag_organization_id") <= order.index(detected) < order.index(REVISION)
    )


def test_rerunning_the_upgrade_is_a_no_op(ddl_session):
    """The invariant the startup runner depends on, executed rather than asserted about."""
    module = _revision_module()
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))
        count = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'media_file' AND column_name = :col"
            ),
            {"col": _COLUMN},
        ).scalar()
        assert count == 1
    finally:
        ddl_session.rollback()


def test_the_downgrade_removes_the_column_and_the_upgrade_restores_it(ddl_session):
    """The downgrade is executed here, not merely read."""
    module = _revision_module()
    conn = ddl_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        conn.execute(text(module.DOWNGRADE_SQL))  # idempotent both ways
        live = {c["name"] for c in inspect(conn).get_columns(_TABLE)}
        assert _COLUMN not in live

        conn.execute(text(module.UPGRADE_SQL))
        live = {c["name"] for c in inspect(conn).get_columns(_TABLE)}
        assert _COLUMN in live
    finally:
        ddl_session.rollback()
