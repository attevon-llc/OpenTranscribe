"""Speaker identity endpoints commit exactly where they did before their queries moved."""

from __future__ import annotations

import uuid

import pytest

from app.models.speaker import SpeakerProfile
from tests.api.commit_counter import endpoint_commits

pytestmark = pytest.mark.usefixtures("speaker_os_seams")


def _profile(db_session, owner) -> SpeakerProfile:
    prof = SpeakerProfile(user_id=owner.id, name=f"Profile {uuid.uuid4().hex[:6]}")
    db_session.add(prof)
    db_session.commit()
    db_session.refresh(prof)
    return prof


def test_profile_confirm_gender_commits_once(client, user_token_headers, normal_user, db_session):
    prof = _profile(db_session, normal_user)
    commits = endpoint_commits(
        client,
        db_session,
        "POST",
        f"/api/speaker-profiles/profiles/{prof.uuid}/confirm-gender",
        params={"gender": "female"},
        headers=user_token_headers,
    )
    assert commits == 1
