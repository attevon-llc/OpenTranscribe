"""A DDL test's clone is its own database, copied from a template the migrate step built.

``fixtures/db_template.py`` is unit-tested against a fake catalog (``test_db_template.py``);
this is the real-server half. It needs Postgres with CREATE DATABASE rights, as every DB-backed
test here does (the dev stack, a ``--fresh`` stack or ``run-backend-tests.sh --throwaway-db``).
"""

from __future__ import annotations

import time

from sqlalchemy import text

from app.db.speaker_indexes import SPEAKER_INDEXES
from tests.fixtures import db_template as tpl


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


def test_clone_slots_are_real_session_locks_shared_across_connections():
    """The slot SQL runs on the server: a second connection gets the next slot, and a freed one back."""
    from app.core.config import settings

    first_admin = tpl._admin_engine(settings.MIGRATION_DATABASE_URL)
    second_admin = tpl._admin_engine(settings.MIGRATION_DATABASE_URL)
    try:
        with first_admin.connect() as one, second_admin.connect() as two:
            a, b = tpl.ConnectionAdmin(one), tpl.ConnectionAdmin(two)
            with tpl._clone_slot(a, time.sleep, time.monotonic) as held:
                assert b.execute(tpl._SLOT_LOCK_SQL, {"i": held})[0][0] is False
                with tpl._clone_slot(b, time.sleep, time.monotonic) as next_held:
                    assert next_held != held
            # Other workers may hold other slots; this one is the only slot known to be free.
            assert b.execute(tpl._SLOT_LOCK_SQL, {"i": held})[0][0] is True
            b.execute(tpl._SLOT_UNLOCK_SQL, {"i": held})
    finally:
        first_admin.dispose()
        second_admin.dispose()
