"""A live recording's dotted title survives every export name (audit D8).

A live recording's ``filename`` is its session title, so ``Standup 10.30`` is a whole name and
not ``Standup 10`` plus an extension. Four export routes cut at the last dot instead of calling
``download_base_name``. The routes are driven for real; the guard below keeps the inline cut out
of those modules.
"""

from __future__ import annotations

import re
import uuid as uuid_pkg
from urllib.parse import unquote

from fastapi import status

from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment

TITLE = "Standup 10.30"
_EXT_RE = re.compile(r"filename\*=UTF-8''(?P<value>[^;]+)$")


def _live_recording(db_session, owner) -> MediaFile:
    file_uuid = str(uuid_pkg.uuid4())
    media_file = MediaFile(
        uuid=file_uuid,
        filename=TITLE,
        title=TITLE,
        storage_path=f"live/{file_uuid}/audio.flac",
        content_type="audio/flac",
        file_size=4096,
        status="completed",
        live=True,
        is_public=False,
        user_id=owner.id,
        redaction_status="done",
        summary_data={"bluf": "The budget was approved.", "brief_summary": "Short."},
    )
    db_session.add(media_file)
    db_session.commit()
    db_session.refresh(media_file)
    db_session.add(
        TranscriptSegment(
            media_file_id=media_file.id, start_time=0.0, end_time=2.0, text="Hello there."
        )
    )
    db_session.commit()
    return media_file


def _saved_name(response) -> str:
    assert response.status_code == status.HTTP_200_OK, response.text
    match = _EXT_RE.search(response.headers["content-disposition"])
    assert match is not None, response.headers["content-disposition"]
    return unquote(match.group("value"))


def test_transcript_export_keeps_the_dotted_title(
    client, user_token_headers, normal_user, db_session
):
    media_file = _live_recording(db_session, normal_user)
    response = client.get(
        f"/api/files/{media_file.uuid}/export", headers=user_token_headers, params={"format": "txt"}
    )
    assert _saved_name(response) == f"{TITLE}.txt"


def test_subtitle_export_keeps_the_dotted_title(
    client, user_token_headers, normal_user, db_session
):
    media_file = _live_recording(db_session, normal_user)
    response = client.get(
        f"/api/files/{media_file.uuid}/subtitles",
        headers=user_token_headers,
        params={"subtitle_format": "srt"},
    )
    assert _saved_name(response) == f"{TITLE}.srt"


def test_summary_export_keeps_the_dotted_title(client, user_token_headers, normal_user, db_session):
    media_file = _live_recording(db_session, normal_user)
    response = client.get(
        f"/api/files/{media_file.uuid}/summary/export",
        headers=user_token_headers,
        params={"format": "md"},
    )
    assert _saved_name(response) == f"{TITLE}-summary.md"
