"""v493 migration + detection-arm consistency (note-template columns on ``summary_prompt``, #562).

The idempotency and downgrade checks run the revision's real SQL in a PRIVATE scratch database
(precedent: ``test_v470_migration_consistency.py``); each takes the suite DDL lock EXCLUSIVE.
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v493_add_summary_prompt_template_fields"
DOWN_REVISION = "v486_drop_removed_feature_leftovers"

_BASE_SQL = "CREATE TABLE summary_prompt (id serial PRIMARY KEY, prompt_text text NOT NULL);"
_TEXTS = ["plain", "accents: café ✓", "multi\nline\r\ntext", ""]


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_detection_arm_returns_v493_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_the_orm_mirrors_the_columns_and_their_checks(db_session):
    from app.db.base import Base

    conn = db_session.connection()
    live = {c["name"]: c for c in inspect(conn).get_columns("summary_prompt")}
    assert set(live) == set(Base.metadata.tables["summary_prompt"].columns.keys())
    assert live["envelope_version"]["nullable"] is True
    assert live["prompt_text_sha256"]["nullable"] is True
    orm_checks = {
        c.name for c in Base.metadata.tables["summary_prompt"].constraints if c.name is not None
    }
    assert {"ck_summary_prompt_envelope_version", "ck_summary_prompt_text_sha256"} <= orm_checks


def test_upgrade_is_idempotent_and_stamps_the_digest_python_would_compute():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v493") as conn:
            conn.execute(text(_BASE_SQL))
            for body in _TEXTS:
                conn.execute(
                    text("INSERT INTO summary_prompt (prompt_text) VALUES (:t)"), {"t": body}
                )
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))

            rows = conn.execute(
                text("SELECT prompt_text, prompt_text_sha256, envelope_version FROM summary_prompt")
            ).all()
            assert sorted(r[0] for r in rows) == sorted(_TEXTS)
            for body, digest, version in rows:
                assert digest == hashlib.sha256(body.encode("utf-8")).hexdigest()
                assert version is None


def test_the_orm_digest_matches_the_one_the_migration_writes():
    from app.models.prompt import SummaryPrompt
    from app.models.prompt import prompt_text_sha256

    for body in _TEXTS:
        assert prompt_text_sha256(body) == hashlib.sha256(body.encode("utf-8")).hexdigest()
        assert SummaryPrompt(name="n", prompt_text=body).prompt_text_sha256 == prompt_text_sha256(
            body
        )


def test_the_checks_refuse_a_malformed_digest_and_a_zero_version():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v493") as conn:
            conn.execute(text(_BASE_SQL))
            conn.execute(text("INSERT INTO summary_prompt (prompt_text) VALUES ('a')"))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text("UPDATE summary_prompt SET envelope_version = 1"))
            for bad_digest in ("", "ABC", "g" * 64, "a" * 63, "A" * 64):
                with pytest.raises(IntegrityError), conn.begin_nested():
                    conn.execute(
                        text("UPDATE summary_prompt SET prompt_text_sha256 = :v"), {"v": bad_digest}
                    )
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(text("UPDATE summary_prompt SET envelope_version = 0"))


def test_the_downgrade_drops_columns_and_checks_and_is_repeatable():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v493") as conn:
            conn.execute(text(_BASE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))

            cols = {c["name"] for c in inspect(conn).get_columns("summary_prompt")}
            assert not cols & {"envelope_version", "prompt_text_sha256"}
            assert not conn.execute(
                text("SELECT 1 FROM pg_constraint WHERE conname LIKE 'ck_summary_prompt_%'")
            ).first()
