"""The ``file_created`` WebSocket payload is one contract for every emitter.

The gallery keys rows on ``file.uuid``; a payload that names the identifier ``id`` produced a
row with no uuid and crashed the open gallery with ``route_param_missing``.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.notifications import file_created_event


def _file() -> MediaFile:
    """A stand-in with the columns the payload reads; the builder never touches the session."""
    row = SimpleNamespace(
        id=7,
        uuid=uuid_pkg.uuid4(),
        filename="clip.mp4",
        status=FileStatus.PENDING,
        content_type="video/mp4",
        file_size=1234,
        title="Clip",
        author="Someone",
        duration=12.5,
        upload_time=datetime(2026, 12, 1, tzinfo=UTC),
    )
    return cast(MediaFile, row)


@pytest.fixture
def sent(monkeypatch):
    calls: list[tuple] = []

    def _capture(user_id, notification_type, data, *, file_uuid, db=None):
        calls.append((user_id, notification_type, data, file_uuid))
        return True

    monkeypatch.setattr(file_created_event, "send_ws_event_for_file", _capture)
    return calls


def test_the_file_row_is_keyed_on_uuid_never_id(sent):
    media_file = _file()

    file_created_event.notify_file_created(3, media_file)

    ((_, ntype, data, file_uuid),) = sent
    assert ntype == "file_created"
    assert file_uuid == media_file.uuid
    assert data["file_id"] == str(media_file.uuid)
    assert data["file"]["uuid"] == str(media_file.uuid)
    assert "id" not in data["file"]


def test_the_request_session_reaches_the_availability_check(monkeypatch):
    seen: list[object] = []

    def _capture(*_args, db=None, **_kwargs):
        seen.append(db)
        return True

    monkeypatch.setattr(file_created_event, "send_ws_event_for_file", _capture)
    request_db = MagicMock(spec=Session)

    file_created_event.notify_file_created(3, _file(), request_db)

    assert seen == [request_db]


def test_the_row_carries_what_the_gallery_card_shows(sent):
    file_created_event.notify_file_created(3, _file())

    row = sent[0][2]["file"]
    assert row["author"] == "Someone"
    assert row["duration"] == 12.5
    assert row["status"] == "pending"
    assert row["upload_time"].startswith("2026-12-01")


def test_every_emitter_uses_the_one_payload_builder():
    """The playlist and URL-import emitters once carried their own copies (one with ``id``)."""
    from app.api.endpoints.files import url_video_import
    from app.tasks.media_sources import media_playlist_processing

    assert not hasattr(url_video_import, "_notify_url_file_created")
    assert not hasattr(media_playlist_processing, "_notify_playlist_file_created")
