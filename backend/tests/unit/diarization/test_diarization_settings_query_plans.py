"""The diarization credential lookups are served by an index. Needs Postgres."""

from __future__ import annotations

import pytest
from app_plan import capture

from app.models.user_diarization_settings import UserDiarizationSettings
from app.services.diarization import diarization_settings_queries as q
from app.services.diarization.factory import get_pyannote_credential
from tests.fixtures.tag_world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def test_the_credential_lookups_are_served_by_an_index(db_session):
    owner = make_user(db_session, "diarq")
    for call in (
        lambda: q.find_user_diarization_settings(db_session, owner.id, "pyannote"),
        lambda: q.find_active_user_diarization(db_session, owner.id, "pyannote"),
    ):
        assert_indexed(db_session, capture(db_session, call), "user_diarization_settings")


def test_the_pyannote_credential_is_the_users_active_row_only(db_session):
    owner = make_user(db_session, "diarcred")
    db_session.add(
        UserDiarizationSettings(
            user_id=owner.id,
            name="p",
            provider="pyannote",
            model_name="precision-3",
            api_key="k",
            is_active=False,
        )
    )
    db_session.commit()
    assert get_pyannote_credential(owner.id, db_session) is None

    db_session.query(UserDiarizationSettings).filter_by(user_id=owner.id).update(
        {"is_active": True}
    )
    db_session.commit()
    assert get_pyannote_credential(owner.id, db_session) is not None
