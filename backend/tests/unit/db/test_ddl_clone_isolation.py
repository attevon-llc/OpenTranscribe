"""A DDL test's clone is its own database, copied from a template the migrate step built.

``fixtures/db_template.py`` is unit-tested against a fake catalog (``test_db_template.py``);
this is the real-server half. It needs Postgres with CREATE DATABASE rights, as every DB-backed
test here does (the dev stack, a ``--fresh`` stack or ``run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

from sqlalchemy import text

from app.db.speaker_indexes import SPEAKER_INDEXES


def test_ddl_in_the_clone_leaves_the_shared_database_alone(ddl_session, db_session):
    """``DROP TABLE scim_token`` would lock ``user`` in the shared database; here it cannot."""
    clone = ddl_session.connection()
    clone_db = clone.execute(text("SELECT current_database()")).scalar()
    shared_db = db_session.execute(text("SELECT current_database()")).scalar()
    assert clone_db != shared_db
    assert clone_db.startswith("ot_t_")

    clone.execute(text("DROP TABLE scim_token CASCADE"))

    assert clone.execute(text("SELECT to_regclass('scim_token')")).scalar() is None
    assert db_session.execute(text("SELECT to_regclass('scim_token')")).scalar() is not None


def test_the_template_is_frozen_and_has_the_post_upgrade_indexes(
    ddl_template, ddl_session, db_session
):
    """Built by ``app.startup.migrate``, not bare alembic: the concurrent indexes are there."""
    frozen = db_session.execute(
        text("SELECT datistemplate, datallowconn FROM pg_database WHERE datname = :n"),
        {"n": ddl_template},
    ).one()
    assert tuple(frozen) == (True, False)

    indexes = {
        row[0]
        for row in ddl_session.execute(
            text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        )
    }
    assert {spec.name for spec in SPEAKER_INDEXES} <= indexes
