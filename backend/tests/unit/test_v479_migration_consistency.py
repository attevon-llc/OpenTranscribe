"""v479 migration + detection-arm consistency (voiceprint upgrade tables, Wave E).

The first three tests are static. The rest run the revision's real ``upgrade()`` / ``downgrade()``
in a PRIVATE scratch database (precedent: ``test_v478_migration_consistency.py``) and take the
suite DDL lock EXCLUSIVE; they need Postgres.
"""

from __future__ import annotations

from typing import cast

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import CheckConstraint
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from app.models import speaker as speaker_model
from app.models import voiceprint_upgrade as model
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v479_add_voiceprint_upgrade"
DOWN_REVISION = "v478_add_pipeline_stage_record"

_TABLES = (
    model.VoiceprintUpgradeRun,
    model.VoiceprintUpgradeItem,
    model.SpeakerIdentityReview,
)

_PREREQUISITES = """
CREATE TABLE "user" (id SERIAL PRIMARY KEY);
CREATE TABLE organization (id SERIAL PRIMARY KEY);
CREATE TABLE media_file (id SERIAL PRIMARY KEY);
CREATE TABLE speaker (id SERIAL PRIMARY KEY);
CREATE TABLE speaker_profile (id SERIAL PRIMARY KEY);
INSERT INTO "user" DEFAULT VALUES;
INSERT INTO "user" DEFAULT VALUES;
INSERT INTO organization DEFAULT VALUES;
INSERT INTO media_file DEFAULT VALUES;
INSERT INTO speaker DEFAULT VALUES;
INSERT INTO speaker DEFAULT VALUES;
INSERT INTO speaker_profile DEFAULT VALUES;
"""


def _apply(conn, fn) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def _flat(sql: str) -> str:
    return sql.replace(" ", "").replace("\n", "")


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_models_declare_what_the_revision_creates():
    module = load_revision_module(REVISION)
    sql = module.UPGRADE_SQL
    flat = _flat(sql)
    for cls in _TABLES:
        table = cast(Table, cls.__table__)
        assert f"CREATETABLEIFNOTEXISTS{table.name}" in flat
        for index in table.indexes:
            assert f"INDEXIFNOTEXISTS{index.name}" in flat, index.name
        for constraint in table.constraints:
            if constraint.name:
                assert constraint.name in sql, constraint.name
        for column in table.columns:
            assert column.name in sql, f"{table.name}.{column.name}"
    # Same CHECK bodies (the vocabulary test pins the literals one by one).
    for cls, name in (
        (model.VoiceprintUpgradeRun, "ck_voiceprint_upgrade_run_throttle"),
        (model.VoiceprintUpgradeItem, "ck_voiceprint_upgrade_item_file_order"),
    ):
        constraint = next(c for c in cast(Table, cls.__table__).constraints if c.name == name)
        assert isinstance(constraint, CheckConstraint), name
        assert _flat(str(constraint.sqltext)) in flat, name
    profile = cast(Table, speaker_model.SpeakerProfile.__table__)
    assert "voice_state" in profile.columns
    assert "ck_speaker_profile_voice_state" in sql


@pytest.mark.parametrize("cls", _TABLES[1:], ids=lambda c: c.__tablename__)
def test_every_foreign_key_column_leads_an_index(cls):
    """A cascade or SET NULL from a parent must not scan the table (rules/database.md).

    The run table is exempt: it holds one row per upgrade (a handful over a deployment's life),
    so ``started_by_user_id``'s SET NULL scans nothing worth an index.
    """
    table = cast(Table, cls.__table__)
    led = {list(index.columns)[0].name for index in table.indexes if len(index.columns)}
    foreign = {fk.parent.name for fk in table.foreign_keys}
    assert len(foreign) >= 3, "control: the table's foreign keys were found"
    assert foreign <= led, f"{table.name}: no leading index on {sorted(foreign - led)}"


def test_detection_arm_returns_v479_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def _run(conn, **values) -> int:
    params = {"state": "running", "kind": "v4", "throttle": 25, **values}
    row = conn.execute(
        text(
            "INSERT INTO voiceprint_upgrade_run (uuid, state, legacy_kind, source_index, "
            "throttle_pct) VALUES (gen_random_uuid(), :state, :kind, 'speakers_v4', :throttle) "
            "RETURNING id"
        ),
        params,
    )
    return int(row.scalar_one())


def _item(conn, run_id: int, **values) -> None:
    params = {"run": run_id, "speaker": 1, "file": 1, "phase": 1, "order": -1, "status": "pending"}
    conn.execute(
        text(
            "INSERT INTO voiceprint_upgrade_item (run_id, speaker_id, media_file_id, phase, "
            "file_order, status) VALUES (:run, :speaker, :file, :phase, :order, :status)"
        ),
        {**params, **values},
    )


def _review(conn, **values) -> None:
    params = {"speaker": 1, "reason": "low_confidence", "resolution": None, "resolved": None}
    conn.execute(
        text(
            "INSERT INTO speaker_identity_review (uuid, speaker_id, media_file_id, owner_user_id, "
            "reason, resolution, resolved_at) VALUES (gen_random_uuid(), :speaker, 1, 1, :reason, "
            ":resolution, CAST(:resolved AS timestamptz))"
        ),
        {**params, **values},
    )


def _rejects(conn, fn, *args, **kwargs) -> None:
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            fn(conn, *args, **kwargs)


def test_the_checks_the_cascades_and_the_repeatable_downgrade():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v479") as conn:
            conn.execute(text(_PREREQUISITES))
            _apply(conn, module.upgrade)
            _apply(conn, module.upgrade)  # idempotent

            # The profile column defaults existing rows and is constrained.
            assert (
                conn.execute(text("SELECT voice_state FROM speaker_profile")).scalar_one() == "ok"
            )
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(text("UPDATE speaker_profile SET voice_state = 'gone'"))

            # Run: CHECKs and the one-open-run index.
            run_id = _run(conn)
            _rejects(conn, _run)  # a second open run
            _rejects(conn, _run, state="paused")
            _run(conn, state="complete")  # closed runs do not count
            _run(conn, state="failed")
            _rejects(conn, _run, state="nope")
            _rejects(conn, _run, state="complete", kind="v9")
            _rejects(conn, _run, state="complete", throttle=4)
            _rejects(conn, _run, state="complete", throttle=101)

            # Item: phase, status, file_order, uniqueness, cascades.
            _item(conn, run_id)
            _rejects(conn, _item, run_id)  # one per (run, speaker)
            _rejects(conn, _item, run_id, speaker=2, phase=4)
            _rejects(conn, _item, run_id, speaker=2, status="almost")
            _rejects(conn, _item, run_id, speaker=2, order=1)  # file_order = -media_file_id

            # Review: reasons, resolutions, at most one OPEN review per speaker and reason.
            _review(conn)
            _rejects(conn, _review)
            _review(conn, reason="outlier")
            _review(conn, resolution="kept", resolved="2026-01-01")
            _review(conn, resolution="kept", resolved="2026-01-02")  # resolved rows may repeat
            _rejects(conn, _review, reason="made_up")
            _rejects(conn, _review, speaker=2, resolution="deleted", resolved="2026-01-01")

            conn.execute(text("DELETE FROM speaker WHERE id = 1"))
            for table in ("voiceprint_upgrade_item", "speaker_identity_review"):
                assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0
            conn.execute(text('DELETE FROM "user" WHERE id = 2'))  # not the owner: rows stay
            assert conn.execute(text("SELECT count(*) FROM voiceprint_upgrade_run")).scalar() == 3

            _apply(conn, module.downgrade)
            _apply(conn, module.downgrade)
            tables = inspect(conn).get_table_names()
            assert not {"voiceprint_upgrade_run", "voiceprint_upgrade_item"} & set(tables)
            assert "speaker_identity_review" not in tables
            columns = {c["name"] for c in inspect(conn).get_columns("speaker_profile")}
            assert "voice_state" not in columns
