"""``POST /files/process-url`` honours the per-file speaker range and model (issue #1201).

The extraction (yt-dlp, network) and the Celery publish are stubbed; the request model, the
validation and the placeholder row are real.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import status
from fixtures.hf_cache import make_complete_repo

import app.api.endpoints.files.url_processing as url_processing
import app.api.endpoints.files.url_request as url_request
import app.api.endpoints.files.url_video_import as url_video_import
from app.models.media import MediaFile
from tests.helpers import media_file_count

URL = "https://vimeo.com/123456"


@pytest.fixture
def url_seams(monkeypatch, hf_cache):
    # The engine honours any catalog model whose files are in the hub cache
    # (services/local_models/model_choice.py): the models these tests accept are on disk,
    # every other one is not, whatever the host happens to have downloaded.
    for repo in ("Systran/faster-whisper-tiny", "Systran/faster-whisper-base"):
        make_complete_repo(hf_cache, repo)
    monkeypatch.setattr(
        url_processing,
        "_extract_video_info",
        lambda *a, **k: ("vid-1201", "A talk", {"extractor": "vimeo", "duration": 60}),
    )
    task_calls: list[dict] = []
    playlist_calls: list[dict] = []

    def _record(into: list[dict]):
        def _delay(**kwargs):
            into.append(kwargs)
            return SimpleNamespace(id="stub-task")

        return _delay

    # Published with apply_async so it can carry the download fairness priority.
    url_record = _record(task_calls)
    monkeypatch.setattr(
        url_video_import.process_youtube_url_task,
        "apply_async",
        lambda kwargs=None, **_options: url_record(**kwargs),
    )
    monkeypatch.setattr(
        url_processing.process_youtube_playlist_task, "delay", _record(playlist_calls)
    )
    return SimpleNamespace(tasks=task_calls, playlists=playlist_calls)


def test_the_range_and_model_are_recorded_on_the_placeholder(
    client, user_token_headers, db_session, url_seams
):
    response = client.post(
        "/api/files/process-url",
        headers=user_token_headers,
        json={
            "url": URL,
            "whisper_model": "tiny",
        },
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    row = db_session.query(MediaFile).filter(MediaFile.uuid == response.json()["uuid"]).one()
    assert row.requested_whisper_model == "tiny"
    assert len(url_seams.tasks) == 1


def test_nothing_entered_records_nothing(client, user_token_headers, db_session, url_seams):
    response = client.post("/api/files/process-url", headers=user_token_headers, json={"url": URL})
    assert response.status_code == status.HTTP_200_OK, response.text
    row = db_session.query(MediaFile).filter(MediaFile.uuid == response.json()["uuid"]).one()
    assert row.requested_whisper_model is None


@pytest.mark.parametrize(
    ("model", "expected_status", "code"),
    [
        ("medium", status.HTTP_409_CONFLICT, "local_model_not_downloaded"),
        ("not-a-model", status.HTTP_400_BAD_REQUEST, "unknown_local_model"),
    ],
    ids=["not-downloaded-model", "unknown-model"],
)
def test_an_unservable_model_is_refused_and_creates_no_file(
    client, user_token_headers, normal_user, db_session, url_seams, model, expected_status, code
):
    before = media_file_count(db_session, normal_user.id)
    response = client.post(
        "/api/files/process-url",
        headers=user_token_headers,
        json={"url": URL, "whisper_model": model},
    )
    assert response.status_code == expected_status, response.text
    assert response.json()["detail"]["code"] == code
    assert media_file_count(db_session, normal_user.id) == before
    assert url_seams.tasks == []


def test_a_playlist_carries_the_options_to_its_task(
    client, user_token_headers, url_seams, monkeypatch
):
    monkeypatch.setattr(
        type(url_request.MediaDownloadService()),
        "is_playlist_url",
        lambda self, url: True,
        raising=False,
    )
    response = client.post(
        "/api/files/process-url",
        headers=user_token_headers,
        json={"url": URL, "whisper_model": "base"},
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    assert url_seams.playlists[0]["transcription_options"] == {
        "whisper_model": "base",
    }
