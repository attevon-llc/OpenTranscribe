"""v497 migration + detection-arm consistency (chunk size moves from the environment to settings).

The seeding rule is a pure function, tested without a database. The two tests that run the
revision's SQL are inside a rolled-back transaction on the shared test database.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module

REVISION = "v497_seed_search_chunk_settings"
DOWN_REVISION = "v496_replace_unserved_local_models"


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_revision_mirrors_the_application_constants():
    from app.core import constants

    module = load_revision_module(REVISION)
    assert module.TARGET_KEY == constants.SEARCH_CHUNK_TARGET_WORDS_KEY
    assert module.OVERLAP_KEY == constants.SEARCH_CHUNK_OVERLAP_WORDS_KEY
    assert module.DEFAULT_TARGET == constants.DEFAULT_SEARCH_CHUNK_TARGET_WORDS
    assert module.DEFAULT_OVERLAP == constants.DEFAULT_SEARCH_CHUNK_OVERLAP_WORDS
    assert module.TARGET_RANGE == constants.SEARCH_CHUNK_TARGET_WORDS_RANGE
    assert module.OVERLAP_RANGE == constants.SEARCH_CHUNK_OVERLAP_WORDS_RANGE


@pytest.mark.parametrize(
    ("env_target", "env_overlap", "expected"),
    [
        (None, None, (200, 40)),
        (300, 60, (300, 60)),
        (300, None, (300, 40)),
        (None, 100, (200, 100)),
        (20, 5, (200, 40)),  # target below the range
        (5000, 40, (200, 40)),  # target above the range
        (100, 100, (200, 40)),  # overlap not below the target
        (100, 300, (200, 40)),  # overlap above the range
    ],
)
def test_seed_values_keep_a_usable_environment_pair_and_replace_the_rest(
    env_target, env_overlap, expected
):
    assert load_revision_module(REVISION).seed_values(env_target, env_overlap) == expected


def _setting(conn, key: str) -> str | None:
    value: str | None = conn.execute(
        text("SELECT value FROM system_settings WHERE key = :k"), {"k": key}
    ).scalar()
    return value


def test_the_upgrade_seeds_from_the_environment_never_overwrites_and_the_downgrade_removes(
    db_session, monkeypatch
):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    monkeypatch.setenv("SEARCH_CHUNK_TARGET_WORDS", "300")
    monkeypatch.setenv("SEARCH_CHUNK_OVERLAP_WORDS", "60")
    try:
        conn.execute(text("DELETE FROM system_settings WHERE key IN (:a, :b)"), _keys(module))
        monkeypatch.setattr(module, "op", _Op(conn))
        module.upgrade()
        assert _setting(conn, module.TARGET_KEY) == "300"
        assert _setting(conn, module.OVERLAP_KEY) == "60"

        conn.execute(
            text("UPDATE system_settings SET value = '250' WHERE key = :k"),
            {"k": module.TARGET_KEY},
        )
        module.upgrade()
        assert _setting(conn, module.TARGET_KEY) == "250", "an admin's edit survives a re-run"

        module.downgrade()
        assert _setting(conn, module.TARGET_KEY) is None
        assert _setting(conn, module.OVERLAP_KEY) is None
    finally:
        db_session.rollback()


def _keys(module) -> dict[str, str]:
    return {"a": module.TARGET_KEY, "b": module.OVERLAP_KEY}


class _Op:
    """Stands in for ``alembic.op`` so the revision's own functions run on the test connection."""

    def __init__(self, conn):
        self._conn = conn

    def get_bind(self):
        return self._conn

    def execute(self, sql):
        self._conn.execute(text(sql) if isinstance(sql, str) else sql)


def test_detection_arm_returns_v497_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)
