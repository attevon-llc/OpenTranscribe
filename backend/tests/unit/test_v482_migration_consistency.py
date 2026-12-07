"""v482 migration + detection-arm consistency (``media_file.playback_profile``).

Executes the revision's SQL rather than grepping its source, and executes it twice, because the
startup runner stamps untracked databases by schema fingerprint and so re-runs a revision over
its own partial output. Needs Postgres.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module

REVISION = "v482_add_media_playback_profile"
DOWN_REVISION = "v481_add_model_licence_acceptance"
_CHECK = "ck_media_file_playback_profile_object"


def _columns(conn) -> dict[str, tuple[str, bool]]:
    return {
        c["name"]: (str(c["type"]).lower(), c["nullable"])
        for c in inspect(conn).get_columns("media_file")
    }


def _check_names(conn) -> set[str]:
    return {c["name"] for c in inspect(conn).get_check_constraints("media_file")}


def test_v482_revision_chain():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_revision_is_vendor_neutral():
    module = load_revision_module(REVISION)
    source = (module.__doc__ or "") + module.UPGRADE_SQL + module.DOWNGRADE_SQL
    assert "clerk" not in source.lower() and "stripe" not in source.lower()


def test_the_column_exists_nullable_jsonb_and_the_orm_mirrors_it(db_session):
    from app.db.base import Base

    assert _columns(db_session.connection())["playback_profile"] == ("jsonb", True)
    table = Base.metadata.tables["media_file"]
    assert table.columns["playback_profile"].nullable is True
    assert _CHECK in {c.name for c in table.constraints}
    assert _CHECK in _check_names(db_session.connection())


def test_the_check_refuses_a_scalar_or_array_and_takes_an_object_or_null(db_session, normal_user):
    conn = db_session.connection()
    probe = text("SELECT conname FROM pg_constraint WHERE conname = :n AND convalidated")
    assert conn.execute(probe, {"n": _CHECK}).scalar() == _CHECK
    for bad in ("1", "[]", '"x"'):
        nested = conn.begin_nested()
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO media_file (uuid, filename, storage_path, content_type, "
                    "file_size, status, user_id, playback_profile) "
                    "SELECT gen_random_uuid(), 'f', 'k-' || gen_random_uuid(), 'audio/mpeg', 1, "
                    "'pending', :uid, CAST(:p AS jsonb)"
                ),
                {"p": bad, "uid": normal_user.id},
            )
        nested.rollback()

    accepted = conn.begin_nested()
    for good in ("{}", '{"v": 1}'):
        conn.execute(
            text(
                "INSERT INTO media_file (uuid, filename, storage_path, content_type, "
                "file_size, status, user_id, playback_profile) "
                "SELECT gen_random_uuid(), 'f', 'k-' || gen_random_uuid(), 'audio/mpeg', 1, "
                "'pending', :uid, CAST(:p AS jsonb)"
            ),
            {"p": good, "uid": normal_user.id},
        )
    accepted.rollback()


@pytest.mark.ddl_exclusive
def test_downgrade_and_upgrade_are_idempotent_and_keep_other_columns(db_session):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        conn.execute(text(module.DOWNGRADE_SQL))
        live = _columns(conn)
        assert "playback_profile" not in live
        assert "playback_path" in live
        assert _CHECK not in _check_names(conn)

        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))
        assert _columns(conn)["playback_profile"] == ("jsonb", True)
        assert _CHECK in _check_names(conn)
    finally:
        db_session.rollback()


def test_detection_arm_returns_v482_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


@pytest.mark.ddl_exclusive
def test_detection_stamps_lower_without_the_marker(db_session):
    from app.db.migrations import _detect_schema_version
    from tests.unit._migration_detection import _chain_order

    conn = db_session.connection()
    try:
        conn.execute(text(f"ALTER TABLE media_file DROP CONSTRAINT {_CHECK}"))
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        db_session.rollback()

    assert detected is not None
    order = _chain_order()
    assert order.index(detected) < order.index(REVISION)
    assert order.index(DOWN_REVISION) <= order.index(detected)


def test_clearing_the_profile_through_the_orm_writes_sql_null_not_json_null(
    db_session, normal_user
):
    """SQLAlchemy writes a Python ``None`` as JSON ``null`` unless the column says otherwise.

    JSON ``null`` is not SQL NULL: the object-only CHECK refuses it, and ``playback_profile IS NULL``
    (the backfill's filter) would never match the row.
    """
    from app.models.media import MediaFile
    from app.services.playback import queries

    row = MediaFile(
        filename="f",
        storage_path="k-clear",
        content_type="audio/mpeg",
        file_size=1,
        status="completed",
        user_id=normal_user.id,
        playback_profile={"v": 1},
    )
    db_session.add(row)
    db_session.commit()

    queries.store_profile(db_session, row.id, None)
    row.playback_profile = None
    db_session.commit()

    assert (
        db_session.execute(
            text("SELECT playback_profile IS NULL FROM media_file WHERE id = :i"), {"i": row.id}
        ).scalar()
        is True
    )
