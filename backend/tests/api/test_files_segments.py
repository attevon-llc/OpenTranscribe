"""Characterization tests for ``files/segments.py``.

Covers ``GET /api/files/{uuid}/segments`` — the lightweight paginated transcript
endpoint. Savepoint-isolated rows roll back at teardown; fabricated segments
exercise the populated path without touching dev data or object storage.
"""

from __future__ import annotations

import uuid

from fastapi import status
from fixtures.keyset_walk import walk_pages

from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment


def _make_file(db_session, owner, *, file_status: str = "completed", **overrides) -> MediaFile:
    file_uuid = str(uuid.uuid4())
    defaults = {
        "uuid": file_uuid,
        "filename": "seg_test.wav",
        "title": "seg_test",
        "storage_path": f"media/test/{file_uuid}.wav",
        "content_type": "audio/wav",
        "file_size": 4096,
        "status": file_status,
        "is_public": False,
        "user_id": owner.id,
    }
    defaults.update(overrides)
    media_file = MediaFile(**defaults)
    db_session.add(media_file)
    db_session.commit()
    db_session.refresh(media_file)
    return media_file


def _add_segments(db_session, media_file, n: int = 3) -> None:
    for i in range(n):
        db_session.add(
            TranscriptSegment(
                media_file_id=media_file.id,
                start_time=float(i),
                end_time=float(i) + 0.9,
                text=f"segment {i}",
            )
        )
    db_session.commit()


def test_segments_include_grouping(client, user_token_headers, normal_user, db_session):
    """The SPA renders ``grouped_segments``; omitting it here meant paginated
    segments were fetched but never displayed (issue #352)."""
    media_file = _make_file(db_session, normal_user)
    _add_segments(db_session, media_file, n=3)
    response = client.get(f"/api/files/{media_file.uuid}/segments", headers=user_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()

    groups = body["grouped_segments"]
    assert len(groups) == 3
    # Groups reference segments by uuid — never copies (the #352 dual-copy bug).
    assert "segments" not in groups[0]
    flat_uuids = [s["uuid"] for s in body["transcript_segments"]]
    assert [u for g in groups for u in g["segment_uuids"]] == flat_uuids
    assert [g["start_segment_index"] for g in groups] == [0, 1, 2]


def test_segments_group_indices_are_global(client, user_token_headers, normal_user, db_session):
    """``start_segment_index`` counts the segments before the cursor — the reading
    progress bar divides it by the total count, so page-local indices go backwards."""
    media_file = _make_file(db_session, normal_user)
    _add_segments(db_session, media_file, n=5)
    url = f"/api/files/{media_file.uuid}/segments"
    first = client.get(url, headers=user_token_headers, params={"segment_limit": 3}).json()
    assert first["next_segment_cursor"]
    response = client.get(
        url,
        headers=user_token_headers,
        params={"segment_limit": 2, "segment_cursor": first["next_segment_cursor"]},
    )
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert [g["start_segment_index"] for g in body["grouped_segments"]] == [3, 4]
    assert body["next_segment_cursor"] is None


def test_a_segment_split_between_two_pages_neither_repeats_nor_skips_a_segment(
    client, user_token_headers, normal_user, db_session
):
    """A segment inserted before the cursor (an edit splitting one) used to push the last
    segment of page 1 onto page 2 with ``segment_offset``; the cursor continues after it."""
    media_file = _make_file(db_session, normal_user)
    _add_segments(db_session, media_file, n=6)
    url = f"/api/files/{media_file.uuid}/segments"
    expected = [
        s["uuid"] for s in client.get(url, headers=user_token_headers).json()["transcript_segments"]
    ]

    def fetch(cursor: str | None) -> tuple[list[str], str | None]:
        params: dict = {"segment_limit": 2, **({"segment_cursor": cursor} if cursor else {})}
        body = client.get(url, headers=user_token_headers, params=params).json()
        return [s["uuid"] for s in body["transcript_segments"]], body["next_segment_cursor"]

    def split_the_first() -> None:
        db_session.add(
            TranscriptSegment(
                media_file_id=media_file.id, start_time=0.5, end_time=0.8, text="split off"
            )
        )
        db_session.commit()

    seen = walk_pages(fetch, between=split_the_first)

    assert seen == expected


def test_a_foreign_segment_cursor_is_422(client, user_token_headers, normal_user, db_session):
    media_file = _make_file(db_session, normal_user)
    response = client.get(
        f"/api/files/{media_file.uuid}/segments",
        headers=user_token_headers,
        params={"segment_cursor": "garbage"},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert response.json() == {"detail": {"code": "invalid_cursor"}}


def test_segments_empty_has_grouping_key(client, user_token_headers, normal_user, db_session):
    """Always present, so the client can concatenate pages without a null guard."""
    media_file = _make_file(db_session, normal_user)
    response = client.get(f"/api/files/{media_file.uuid}/segments", headers=user_token_headers)
    assert response.json()["grouped_segments"] == []


def test_segments_limit_above_cap_422(client, user_token_headers, normal_user, db_session):
    """Bounded so a jump-to-end can't request an entire 50k-segment transcript."""
    media_file = _make_file(db_session, normal_user)
    response = client.get(
        f"/api/files/{media_file.uuid}/segments",
        headers=user_token_headers,
        params={"segment_limit": 50_000},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_segments_owner_populated(client, user_token_headers, normal_user, db_session):
    media_file = _make_file(db_session, normal_user)
    _add_segments(db_session, media_file, n=3)
    response = client.get(f"/api/files/{media_file.uuid}/segments", headers=user_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["total_segments"] == 3
    assert len(body["transcript_segments"]) == 3


def test_segments_empty(client, user_token_headers, normal_user, db_session):
    media_file = _make_file(db_session, normal_user)
    response = client.get(f"/api/files/{media_file.uuid}/segments", headers=user_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["total_segments"] == 0
    assert body["transcript_segments"] == []


def test_segments_pagination(client, user_token_headers, normal_user, db_session):
    media_file = _make_file(db_session, normal_user)
    _add_segments(db_session, media_file, n=5)
    response = client.get(
        f"/api/files/{media_file.uuid}/segments",
        headers=user_token_headers,
        params={"segment_limit": 2},
    )
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["total_segments"] == 5
    assert len(body["transcript_segments"]) == 2
    assert body["next_segment_cursor"]


def test_segments_limit_zero_422(client, user_token_headers, normal_user, db_session):
    """``segment_limit`` is constrained ge=1."""
    media_file = _make_file(db_session, normal_user)
    response = client.get(
        f"/api/files/{media_file.uuid}/segments",
        headers=user_token_headers,
        params={"segment_limit": 0},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_segments_unauthorized(client, normal_user, db_session):
    media_file = _make_file(db_session, normal_user)
    response = client.get(f"/api/files/{media_file.uuid}/segments")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_segments_other_user_forbidden(client, other_user_auth_headers, normal_user, db_session):
    media_file = _make_file(db_session, normal_user)
    response = client.get(f"/api/files/{media_file.uuid}/segments", headers=other_user_auth_headers)
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "File not found"


def test_segments_nonexistent_404(client, user_token_headers):
    response = client.get(f"/api/files/{uuid.uuid4()}/segments", headers=user_token_headers)
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "File not found"


def test_segments_malformed_uuid_422(client, user_token_headers):
    """``segments`` declares ``file_uuid: UUID`` → FastAPI 422 (NOT 400)."""
    response = client.get("/api/files/not-a-uuid/segments", headers=user_token_headers)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
