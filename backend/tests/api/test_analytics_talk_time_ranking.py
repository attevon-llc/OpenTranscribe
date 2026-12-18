"""``GET /api/files/{uuid}/analytics`` sends talk time ranked, with each speaker's share.

The file-detail panel renders ``talk_time.by_speaker`` in the order it arrives and shows each
``percent``; it no longer sorts or divides. A row stored before the ranked shape holds a
``{speaker: seconds}`` map, so the test stores one and reads it back through the route.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import status

from app.models.analytics import Analytics
from app.models.media import MediaFile

pytestmark = pytest.mark.usefixtures("speaker_os_seams")


def _file_with_stored_analytics(db_session, owner, overall: dict) -> MediaFile:
    mf = MediaFile(
        user_id=owner.id,
        filename="a.wav",
        storage_path=f"test/{uuid.uuid4().hex}.wav",
        file_size=1024,
        content_type="audio/wav",
        status="completed",
    )
    db_session.add(mf)
    db_session.flush()
    db_session.add(Analytics(media_file_id=mf.id, overall_analytics=overall, version="1.0"))
    db_session.commit()
    return mf


def test_talk_time_arrives_ranked_with_every_key(
    client, user_token_headers, normal_user, db_session
):
    mf = _file_with_stored_analytics(
        db_session,
        normal_user,
        {
            "word_count": 10,
            "talk_time": {
                "by_speaker": {"SPEAKER_01": 20.0, "SPEAKER_00": 60.0, "B": 20.0},
                "total": 100.0,
            },
        },
    )

    resp = client.get(f"/api/files/{mf.uuid}/analytics", headers=user_token_headers)

    assert resp.status_code == status.HTTP_200_OK, resp.json()
    overall = resp.json()["analytics"]["overall_analytics"]
    assert overall["talk_time"]["by_speaker"] == [
        {"speaker": "SPEAKER_00", "seconds": 60.0, "percent": 60.0},
        {"speaker": "B", "seconds": 20.0, "percent": 20.0},
        {"speaker": "SPEAKER_01", "seconds": 20.0, "percent": 20.0},
    ]
    # Keys the stored row lacks are still sent, so the panel needs no defaults of its own.
    assert overall["turn_taking"] == {"by_speaker": {}, "total_turns": 0}
    assert overall["questions"] == {"by_speaker": {}, "total": 0}


def test_no_talk_time_means_zero_shares(client, user_token_headers, normal_user, db_session):
    mf = _file_with_stored_analytics(
        db_session, normal_user, {"talk_time": {"by_speaker": {"SPEAKER_00": 0.0}, "total": 0.0}}
    )

    resp = client.get(f"/api/files/{mf.uuid}/analytics", headers=user_token_headers)

    assert resp.status_code == status.HTTP_200_OK, resp.json()
    by_speaker = resp.json()["analytics"]["overall_analytics"]["talk_time"]["by_speaker"]
    assert by_speaker == [{"speaker": "SPEAKER_00", "seconds": 0.0, "percent": 0.0}]
