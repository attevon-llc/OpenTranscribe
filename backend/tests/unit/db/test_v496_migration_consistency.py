"""v496 migration + detection-arm consistency (stored models the engine does not serve).

Like ``test_v486_migration_consistency`` this EXECUTES the revision's own functions rather than
grepping its source: up, a second up (the startup runner can re-run a revision), then down. The
rows are seeded inside the test's transaction and rolled back, so the shared database keeps its
data.
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import assert_follows_with_single_head
from tests.unit.support._migration_detection import load_revision_module

REVISION = "v496_replace_unserved_local_models"
DOWN_REVISION = "v495_add_llm_connection_is_enabled"
#: A choice no release serves: a repository outside the catalog, stored by an older release.
CUSTOM = "someone/faster-whisper-custom"
CUSTOM_SHORT = "custom-ct2"


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_record_key_is_the_one_the_application_reads():
    from app.core.constants.asr import ASR_MODEL_REPLACEMENT_RECORD_KEY

    assert load_revision_module(REVISION).RECORD_KEY == ASR_MODEL_REPLACEMENT_RECORD_KEY


def test_the_revision_keeps_a_saved_choice_of_every_model_the_engine_serves():
    """Only a name nothing serves is replaced: a v0.6.1 choice of large-v2, medium.en or a
    distil build runs as itself, and faster-whisper's short names (`large`, `turbo`) resolve to
    a served model."""
    from app.core import local_asr_catalog

    module = load_revision_module(REVISION)
    served = {m.id for m in local_asr_catalog.offered_models("self_hosted")}
    assert set(module.SERVED_MODEL_IDS) == served
    for alias in module.SERVED_ALIASES:
        assert local_asr_catalog.canonical_id(alias) in served, alias
    assert {"large-v2", "medium.en", "distil-large-v3"} <= set(module.SERVED_MODEL_IDS)
    assert "nyrahealth/faster_CrisperWhisper" in module.SERVED_MODEL_IDS
    assert "crisperwhisper" in module.SERVED_ALIASES
    assert module.DEFAULT_MODEL_ID == local_asr_catalog.DEFAULT_MODEL_ID


def _put_setting(conn, key: str, value: str) -> None:
    conn.execute(
        text(
            "INSERT INTO system_settings (key, value) VALUES (:k, :v) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
        ),
        {"k": key, "v": value},
    )


def _setting(conn, key: str) -> str | None:
    value: str | None = conn.execute(
        text("SELECT value FROM system_settings WHERE key = :k"), {"k": key}
    ).scalar()
    return value


def _seed(db_session, user) -> dict[str, int]:
    from app.models.media import MediaFile
    from app.models.user_asr_settings import UserASRSettings

    ids: dict[str, int] = {}
    for label, model in (
        ("local_custom", CUSTOM),
        ("local_crisper", "nyrahealth/faster_CrisperWhisper"),
        ("local_served", "parakeet-tdt-0.6b-v3"),
        ("local_large_v2", "large-v2"),
    ):
        row = UserASRSettings(
            user_id=user.id,
            name=f"v496-{label}-{uuid.uuid4().hex[:6]}",
            provider="local",
            model_name=model,
        )
        db_session.add(row)
        db_session.flush()
        ids[label] = int(row.id)
    cloud = UserASRSettings(
        user_id=user.id,
        name=f"v496-cloud-{uuid.uuid4().hex[:6]}",
        provider="deepgram",
        model_name="nova-3",
    )
    db_session.add(cloud)
    db_session.flush()
    ids["cloud"] = int(cloud.id)
    for label, status, requested in (
        ("queued_custom", "pending", CUSTOM_SHORT),
        ("done_custom", "completed", CUSTOM_SHORT),
        ("queued_crisper", "pending", "crisperwhisper"),
        ("queued_small", "pending", "small"),
        ("queued_turbo", "pending", "large-v3-turbo"),
    ):
        media = MediaFile(
            uuid=uuid.uuid4(),
            user_id=user.id,
            filename=f"v496-{label}.wav",
            storage_path=f"v496/{uuid.uuid4().hex}.wav",
            file_size=1,
            content_type="audio/wav",
            status=status,
            requested_whisper_model=requested,
        )
        db_session.add(media)
        db_session.flush()
        ids[label] = int(media.id)
    return ids


def _config_model(conn, row_id: int) -> str:
    model: str = conn.execute(
        text("SELECT model_name FROM user_asr_settings WHERE id = :i"), {"i": row_id}
    ).scalar_one()
    return model


def _requested(conn, row_id: int) -> str:
    model: str = conn.execute(
        text("SELECT requested_whisper_model FROM media_file WHERE id = :i"), {"i": row_id}
    ).scalar_one()
    return model


def test_the_upgrade_replaces_records_and_reruns_as_a_no_op_and_the_downgrade_restores(
    db_session, normal_user
):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        conn.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY})
        _put_setting(conn, "asr.local_model", CUSTOM_SHORT)
        ids = _seed(db_session, normal_user)

        record = module.replace_and_record(conn)

        assert _setting(conn, "asr.local_model") == "large-v3-turbo"
        assert _config_model(conn, ids["local_custom"]) == "large-v3-turbo"
        assert _config_model(conn, ids["local_crisper"]) == "nyrahealth/faster_CrisperWhisper"
        assert _config_model(conn, ids["local_served"]) == "parakeet-tdt-0.6b-v3"
        assert _config_model(conn, ids["local_large_v2"]) == "large-v2", "a served choice is kept"
        assert _config_model(conn, ids["cloud"]) == "nova-3"
        assert _requested(conn, ids["queued_custom"]) == "large-v3-turbo"
        assert _requested(conn, ids["queued_crisper"]) == "crisperwhisper", "a served alias is kept"
        assert _requested(conn, ids["queued_small"]) == "small", "a served request is kept"
        assert _requested(conn, ids["done_custom"]) == CUSTOM_SHORT, "history is kept"
        stored = json.loads(_setting(conn, module.RECORD_KEY) or "{}")
        assert stored == record
        assert stored["local_model"] == CUSTOM_SHORT
        assert stored["user_asr_settings"] == {str(ids["local_custom"]): CUSTOM}
        assert stored["media_file"] == {str(ids["queued_custom"]): CUSTOM_SHORT}
        assert stored["notice_dismissed"] is False

        assert module.replace_and_record(conn) == {}, "a re-run changes nothing"
        assert json.loads(_setting(conn, module.RECORD_KEY) or "{}") == record

        module.restore_from_record(conn)

        assert _setting(conn, "asr.local_model") == CUSTOM_SHORT
        assert _config_model(conn, ids["local_custom"]) == CUSTOM
        assert _requested(conn, ids["queued_custom"]) == CUSTOM_SHORT
        assert _requested(conn, ids["queued_small"]) == "small"
        assert _requested(conn, ids["queued_turbo"]) == "large-v3-turbo"
        assert _setting(conn, module.RECORD_KEY) is None
        module.restore_from_record(conn)  # a second downgrade finds no record
    finally:
        db_session.rollback()


def test_the_downgrade_leaves_a_value_changed_since_the_upgrade(db_session, normal_user):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        conn.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY})
        _put_setting(conn, "asr.local_model", CUSTOM_SHORT)
        module.replace_and_record(conn)
        _put_setting(conn, "asr.local_model", "parakeet-tdt-0.6b-v2")

        module.restore_from_record(conn)

        assert _setting(conn, "asr.local_model") == "parakeet-tdt-0.6b-v2"
    finally:
        db_session.rollback()


def test_detection_arm_returns_v496_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


@pytest.mark.parametrize("record_present", [True, False])
def test_detection_keys_on_the_record_row(db_session, record_present):
    from app.db.migrations import _detect_schema_version

    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        if record_present:
            _put_setting(conn, module.RECORD_KEY, "{}")
        else:
            conn.execute(
                text("DELETE FROM system_settings WHERE key = :k"), {"k": module.RECORD_KEY}
            )
        # v497's marker row would make the ladder answer one revision higher.
        conn.execute(text("DELETE FROM system_settings WHERE key = 'search.chunk_target_words'"))
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        db_session.rollback()

    assert (detected == REVISION) is record_present
