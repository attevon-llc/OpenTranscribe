"""Saving the auto-label settings reads the user's rows once, not once per field."""

from __future__ import annotations

import pytest
from app_plan import capture

from app.models.prompt import UserSetting
from app.services.tags.auto_label_settings import get_user_auto_label_settings
from app.services.tags.auto_label_settings import save_user_auto_label_settings
from app.services.tags.auto_label_settings_queries import settings_by_key
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit

ALL_FIELDS = {
    "enabled": False,
    "confidence_threshold": 0.4,
    "tags_enabled": False,
    "collections_enabled": False,
    "bulk_grouping_enabled": False,
}


def test_a_save_updates_rows_in_place_and_creates_missing_ones(db_session):
    user = make_user(db_session, "als_save")
    save_user_auto_label_settings(db_session, user.id, {"enabled": False})

    save_user_auto_label_settings(db_session, user.id, ALL_FIELDS)

    rows = settings_by_key(db_session, user.id, ["auto_label_enabled", "auto_label_tags_enabled"])
    assert {k: v.setting_value for k, v in rows.items()} == {
        "auto_label_enabled": "false",
        "auto_label_tags_enabled": "false",
    }
    assert db_session.query(UserSetting).filter(UserSetting.user_id == user.id).count() == 5
    assert get_user_auto_label_settings(db_session, user.id)["confidence_threshold"] == 0.4


def test_a_save_selects_the_users_rows_once(db_session):
    user = make_user(db_session, "als_count")

    statements = capture(
        db_session, lambda: save_user_auto_label_settings(db_session, user.id, ALL_FIELDS)
    )

    selects = [c for c in statements if c.statement.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1, [c.statement for c in selects]


def test_the_read_is_served_by_an_index(db_session):
    user = make_user(db_session, "als_plan")

    assert_indexed(
        db_session,
        capture(db_session, lambda: settings_by_key(db_session, user.id, ["auto_label_enabled"])),
    )
