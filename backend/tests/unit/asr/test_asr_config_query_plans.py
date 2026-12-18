"""The saved-ASR-configuration queries are served by indexes, and the factory's lookups go
through them. Needs Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``)."""

from __future__ import annotations

import uuid

import pytest
from app_plan import capture

from app.models.user_asr_settings import UserASRSettings
from app.services.asr import asr_config_queries as q
from app.services.asr.factory import ASRProviderFactory
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def _config(db, owner) -> UserASRSettings:
    row = UserASRSettings(
        user_id=owner.id, name=f"cfg-{uuid.uuid4().hex[:6]}", provider="local", model_name="m"
    )
    db.add(row)
    db.commit()
    return row


def test_every_config_query_is_served_by_an_index(db_session):
    owner = make_user(db_session, "asrq")
    cfg = _config(db_session, owner)
    calls = {
        "list_own_asr_configs": lambda: q.list_own_asr_configs(db_session, owner.id),
        "user_has_asr_config": lambda: q.user_has_asr_config(db_session, owner.id),
        "find_shared_asr_config_in_tenant": lambda: q.find_shared_asr_config_in_tenant(
            db_session, cfg.id, None
        ),
        "list_shared_asr_configs": lambda: q.list_shared_asr_configs(db_session, owner.id, None),
        "list_admin_shared_asr_configs": lambda: q.list_admin_shared_asr_configs(
            db_session, None, ["admin"]
        ),
        "find_asr_config_by_uuid": lambda: q.find_asr_config_by_uuid(
            db_session, cfg.uuid, owner.id
        ),
        "find_usable_asr_config_by_id": lambda: q.find_usable_asr_config_by_id(
            db_session, cfg.id, owner.id
        ),
        "find_usable_asr_config_by_uuid": lambda: q.find_usable_asr_config_by_uuid(
            db_session, cfg.uuid, owner.id
        ),
        "find_own_asr_config_by_name": lambda: q.find_own_asr_config_by_name(
            db_session, owner.id, cfg.name
        ),
        "list_promotable_asr_configs": lambda: q.list_promotable_asr_configs(
            db_session, owner.id, cfg.id
        ),
        "asr_config_uuid_by_id": lambda: q.asr_config_uuid_by_id(db_session, cfg.id),
        "delete_all_own_asr_configs": lambda: q.delete_all_own_asr_configs(db_session, owner.id),
    }
    for name, call in calls.items():
        assert_indexed(db_session, capture(db_session, call), "user_asr_settings"), name


def test_the_active_config_lookup_follows_the_pointer_through_the_queries(db_session):
    owner = make_user(db_session, "asrptr")
    cfg = _config(db_session, owner)
    from app.services.accounts.user_setting_queries import upsert_user_setting

    upsert_user_setting(db_session, owner.id, "active_asr_config_id", str(cfg.id))
    db_session.commit()

    found = ASRProviderFactory._active_config_row(owner.id, db_session)

    assert found is not None and found.id == cfg.id
