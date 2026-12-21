"""A file under takedown is refused by every action that processes or replaces its content (D-046).

Owner ruling 2026-12-21: quarantined files are quarantined for a reason. Reprocess (every stage),
retry, bulk rework, a presigned completion, an upload onto the row and a multipart part signing
all answer 409 ``file_under_takedown`` (one ``FILE_UNDER_TAKEDOWN`` row per file in a bulk batch)
before anything is cancelled, deleted, stored or dispatched, so the transcript the takedown is
about survives. Each refusal is paired with the same call on a file that is not quarantined,
which gets past the takedown check, so a refusal can never mean "this path always refuses".
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import status

from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment

TAKEDOWN = "file_under_takedown"


@pytest.fixture(autouse=True)
def _no_object_store(monkeypatch):
    """The presigned completion's storage phase answers 400 here: no object store is reached."""
    from fastapi import HTTPException

    from app.api.endpoints.files import complete_upload

    def _absent(*_args: Any, **_kwargs: Any) -> int:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="no object (test)")

    monkeypatch.setattr(complete_upload, "_verify_object_landed", _absent)


def _file(db_session, owner, *, quarantined: bool, file_status: str = "error") -> MediaFile:
    file_uuid = str(uuid.uuid4())
    media_file = MediaFile(
        uuid=file_uuid,
        filename="takedown.wav",
        title="takedown",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=4096,
        status="quarantined" if quarantined else file_status,
        pre_quarantine_status=file_status if quarantined else None,
        is_quarantined=quarantined,
        is_public=False,
        user_id=owner.id,
    )
    db_session.add(media_file)
    db_session.flush()
    db_session.add(
        TranscriptSegment(media_file_id=media_file.id, start_time=0.0, end_time=1.0, text="kept")
    )
    db_session.commit()
    db_session.refresh(media_file)
    return media_file


def _segments(db_session, file_id: int) -> int:
    db_session.expire_all()
    return int(db_session.query(TranscriptSegment).filter_by(media_file_id=file_id).count())


def _refused(response: Any) -> bool:
    if response.status_code != status.HTTP_409_CONFLICT:
        return False
    detail = response.json().get("detail")
    return isinstance(detail, dict) and detail.get("error") == TAKEDOWN


Call = Callable[[Any, dict[str, str], MediaFile], Any]

ROUTES: dict[str, Call] = {
    "full reprocess": lambda c, h, f: c.post(f"/api/files/{f.uuid}/reprocess", headers=h),
    "selective reprocess": lambda c, h, f: c.post(
        f"/api/files/{f.uuid}/reprocess", headers=h, json={"stages": ["rediarize"]}
    ),
    "user retry": lambda c, h, f: c.post(f"/api/my-files/{f.uuid}/retry", headers=h),
    "admin retry": lambda c, h, f: c.post(f"/api/tasks/retry/{f.uuid}", headers=h),
    "complete upload": lambda c, h, f: c.post(
        "/api/files/complete", headers=h, json={"file_id": str(f.uuid)}
    ),
    "multipart parts": lambda c, h, f: c.post(
        "/api/files/multipart/parts",
        headers=h,
        json={"file_id": str(f.uuid), "upload_id": "u-1", "part_numbers": [1]},
    ),
    "upload onto the row": lambda c, h, f: c.post(
        "/api/files",
        headers={**h, "X-File-ID": str(f.uuid)},
        files={"file": ("takedown.wav", b"RIFF\x00\x00\x00\x00WAVEfmt ", "audio/wav")},
    ),
}


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_a_content_action_on_a_file_under_takedown_is_a_409_and_keeps_the_transcript(
    route, client, admin_token_headers, admin_user, db_session
):
    media_file = _file(db_session, admin_user, quarantined=True)
    file_id = int(media_file.id)

    response = ROUTES[route](client, admin_token_headers, media_file)

    assert _refused(response), response.text
    assert _segments(db_session, file_id) == 1
    refreshed = db_session.get(MediaFile, file_id, populate_existing=True)
    assert refreshed is not None
    assert (refreshed.status, refreshed.pre_quarantine_status) == ("quarantined", "error")


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_the_same_action_on_a_file_not_under_takedown_passes_the_takedown_check(
    route, client, admin_token_headers, admin_user, db_session
):
    media_file = _file(db_session, admin_user, quarantined=False)

    response = ROUTES[route](client, admin_token_headers, media_file)

    assert not _refused(response), response.text


@pytest.mark.parametrize("action", ["retry", "reprocess", "recover", "summarize"])
def test_a_bulk_rework_verb_names_each_file_under_takedown_and_changes_nothing(
    action, client, admin_token_headers, admin_user, db_session
):
    held = _file(db_session, admin_user, quarantined=True)
    held_id = int(held.id)

    response = client.post(
        "/api/files/management/bulk-action",
        headers=admin_token_headers,
        json={"file_uuids": [str(held.uuid)], "action": action},
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    [row] = response.json()
    assert (row["success"], row["error"]) == (False, "FILE_UNDER_TAKEDOWN")
    assert _segments(db_session, held_id) == 1


def test_a_bulk_rework_verb_reaches_a_file_not_under_takedown(
    client, admin_token_headers, admin_user, db_session
):
    free = _file(db_session, admin_user, quarantined=False)

    response = client.post(
        "/api/files/management/bulk-action",
        headers=admin_token_headers,
        json={"file_uuids": [str(free.uuid)], "action": "reprocess"},
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    [row] = response.json()
    assert row.get("error") != "FILE_UNDER_TAKEDOWN"
