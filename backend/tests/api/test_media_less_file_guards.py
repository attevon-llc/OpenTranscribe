"""An imported transcript has no media: every surface that needs one refuses it (plan 12.6).

Each fetch surface answers 404 (there is no such resource) and each action that needs the
recording answers 409 with the reason, BEFORE anything is cleared, queued or presigned. Every
refusal is paired with a control: the same call on an uploaded file does not hit the guard.
The storage client is a tripwire, so a route that reached storage would fail the test.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import status

from app.core.media_origin import IMPORTED_CONTENT_TYPE
from app.core.media_origin import NO_MEDIA_PREFIX
from app.core.media_origin import SOURCE_KIND_IMPORT
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.media import TranscriptSegment
from app.services.storage import minio_service

pytestmark = pytest.mark.unit

NO_MEDIA = "This file is an imported transcript, so it has no media."


class _Tripwire:
    def __getattr__(self, name):
        raise AssertionError(f"object storage was reached ({name}) for a media-less file")


@pytest.fixture(autouse=True)
def storage_tripwire(monkeypatch):
    monkeypatch.setattr(minio_service, "minio_client", _Tripwire())


def _make(db_session, owner, *, imported: bool) -> MediaFile:
    file_uuid = str(uuid.uuid4())
    row = MediaFile(
        uuid=file_uuid,
        filename="standup.srt" if imported else "standup.wav",
        title="standup",
        storage_path="pending" if imported else f"media/test/{file_uuid}.wav",
        content_type=IMPORTED_CONTENT_TYPE if imported else "audio/wav",
        source_kind=SOURCE_KIND_IMPORT if imported else None,
        file_size=0 if imported else 4096,
        status=FileStatus.COMPLETED,
        duration=5.0,
        is_public=False,
        user_id=owner.id,
        waveform_data={"waveform_1000": {"waveform": [0, 1, 2], "duration": 5.0}},
    )
    db_session.add(row)
    db_session.flush()
    if imported:
        row.storage_path = f"{NO_MEDIA_PREFIX}user_{owner.id}/file_{row.id}.imported"
    db_session.add(
        TranscriptSegment(
            uuid=uuid.uuid4(), media_file_id=row.id, start_time=0.0, end_time=1.0, text="Hello."
        )
    )
    db_session.commit()
    db_session.refresh(row)
    return row


@pytest.fixture
def imported(db_session, normal_user) -> MediaFile:
    return _make(db_session, normal_user, imported=True)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "waveform"),
        ("get", "waveform/peaks"),
        ("post", "waveform/generate"),
        ("post", "prepare-download?mode=audio_original"),
        ("get", "download-stream?mode=audio_original"),
        ("get", "stream-url?media_type=video"),
        ("get", "stream-url?media_type=audio"),
        ("post", "playback-session"),
    ],
)
def test_every_fetch_surface_answers_404_without_touching_storage(
    client, user_token_headers, imported, method, path
):
    kwargs = {"json": {"reason": "server_route"}} if path == "playback-session" else {}
    response = getattr(client, method)(
        f"/api/files/{imported.uuid}/{path}", headers=user_token_headers, **kwargs
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND, response.text
    assert response.json()["detail"] == NO_MEDIA


def test_the_waveform_of_an_uploaded_file_is_served_as_before(
    client, user_token_headers, normal_user, db_session
):
    """Control: the guard keys on source_kind, not on the route."""
    uploaded = _make(db_session, normal_user, imported=False)
    response = client.get(f"/api/files/{uploaded.uuid}/waveform", headers=user_token_headers)
    assert response.status_code == status.HTTP_200_OK


@pytest.mark.parametrize("body", [{}, {"stages": ["transcription"]}, {"stages": ["rediarize"]}])
@pytest.mark.parametrize("stage_refused", ["speaker_llm", "speaker_clustering"])
def test_reprocess_stages_that_need_the_recording_are_refused_with_the_transcript_intact(
    client, user_token_headers, db_session, imported, body, stage_refused
):
    for payload in (body, {"stages": ["summarization", stage_refused]}):
        response = client.post(
            f"/api/files/{imported.uuid}/reprocess", headers=user_token_headers, json=payload
        )
        assert response.status_code == status.HTTP_409_CONFLICT, response.text
        assert "imported transcript" in response.json()["detail"]
    db_session.expire_all()
    assert (
        db_session.query(TranscriptSegment)
        .filter(TranscriptSegment.media_file_id == imported.id)
        .count()
        == 1
    )


@pytest.mark.parametrize(
    "stage", ["summarization", "topic_extraction", "search_indexing", "analytics"]
)
def test_transcript_derived_stages_still_run_on_an_imported_file(
    client, user_token_headers, imported, stage
):
    response = client.post(
        f"/api/files/{imported.uuid}/reprocess",
        headers=user_token_headers,
        json={"stages": [stage]},
    )
    assert response.status_code == status.HTTP_200_OK, response.text


def test_the_detail_says_what_the_file_is_and_offers_no_media_download(
    client, user_token_headers, normal_user, db_session, imported
):
    imported.metadata_important = {"import": {"source_format": "srt"}}
    db_session.commit()
    uploaded = _make(db_session, normal_user, imported=False)

    mine = client.get(f"/api/files/{imported.uuid}", headers=user_token_headers).json()
    theirs = client.get(f"/api/files/{uploaded.uuid}", headers=user_token_headers).json()

    assert mine["source_kind"] == "import"
    assert mine["import_format"] == "SubRip (SRT)"
    assert mine["download_url"] is None
    assert theirs["source_kind"] is None
    assert theirs["import_format"] is None
    assert theirs["download_url"] is not None, "control: an upload still gets its download"


def test_the_gallery_can_filter_to_imported_transcripts(
    client, user_token_headers, normal_user, db_session, imported
):
    uploaded = _make(db_session, normal_user, imported=False)

    only = client.get("/api/files", headers=user_token_headers, params={"imported": "true"}).json()
    media = client.get(
        "/api/files", headers=user_token_headers, params={"imported": "false"}
    ).json()

    assert [f["uuid"] for f in only["items"]] == [str(imported.uuid)]
    assert str(uploaded.uuid) in [f["uuid"] for f in media["items"]]
    assert str(imported.uuid) not in [f["uuid"] for f in media["items"]]
