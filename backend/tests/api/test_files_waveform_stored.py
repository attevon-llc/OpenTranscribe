"""The waveform routes serve the stored waveform and never decode media inside a request.

The pipeline and the engine store ``waveform_<N>`` entries carrying ``data``; the older ffmpeg
task stored ``waveform``. Both must be served. A file with no stored waveform answers 202 and
queues generation on a worker: an API worker must not download the object and run ffmpeg.
"""

from __future__ import annotations

import pytest
from fastapi import status
from fixtures.media_rows import add_media_file

_MODULE = "app.api.endpoints.files.waveform"


class _FakeRedis:
    """``SET NX`` semantics for the once-per-window enqueue guard."""

    def __init__(self) -> None:
        self.keys: set[str] = set()

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.keys:
            return False
        self.keys.add(key)
        return True


@pytest.fixture
def no_decode(monkeypatch):
    """Fail the test if a request reaches object storage; record queued generations."""

    def _no_download(*_args, **_kwargs):
        raise AssertionError("the request downloaded the media object")

    monkeypatch.setattr(f"{_MODULE}.download_file", _no_download, raising=False)
    queued: list[str] = []

    def _queue(file_uuid: str, skip_existing: bool = True) -> str:
        queued.append(file_uuid)
        return "task-1"

    monkeypatch.setattr(f"{_MODULE}.trigger_waveform_generation", _queue)
    guard = _FakeRedis()
    monkeypatch.setattr(f"{_MODULE}.get_request_redis", lambda: guard)
    return queued


def _file(db_session, owner, waveform_data):
    return add_media_file(db_session, owner.id, prefix="wave", waveform_data=waveform_data)


def _entry(points: list[int], key: str = "data") -> dict:
    return {key: points, "samples": len(points), "duration": 5.0, "sample_rate": 22050}


def test_engine_shaped_waveform_is_served_without_touching_storage(
    client, user_token_headers, normal_user, db_session, no_decode
):
    row = _file(db_session, normal_user, {"waveform_1000": _entry([0, 128, 255])})

    response = client.get(
        f"/api/files/{row.uuid}/waveform?samples=1000", headers=user_token_headers
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["waveform"] == [0, 128, 255]
    assert body["duration"] == 5.0
    assert body["file_id"] == str(row.uuid)
    assert no_decode == []


def test_ffmpeg_task_shaped_waveform_is_served(
    client, user_token_headers, normal_user, db_session, no_decode
):
    row = _file(db_session, normal_user, {"waveform_1000": _entry([5, 6], key="waveform")})

    response = client.get(
        f"/api/files/{row.uuid}/waveform?samples=1000", headers=user_token_headers
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["waveform"] == [5, 6]


def test_nearest_stored_resolution_is_served_when_the_exact_one_is_missing(
    client, user_token_headers, normal_user, db_session, no_decode
):
    row = _file(
        db_session,
        normal_user,
        {"waveform_500": _entry([1] * 3), "waveform_2000": _entry([9] * 4)},
    )

    response = client.get(
        f"/api/files/{row.uuid}/waveform?samples=1500", headers=user_token_headers
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["waveform"] == [9] * 4
    assert no_decode == []


def test_missing_waveform_queues_generation_once_and_answers_202(
    client, user_token_headers, normal_user, db_session, no_decode
):
    row = _file(db_session, normal_user, None)

    first = client.get(f"/api/files/{row.uuid}/waveform", headers=user_token_headers)
    second = client.get(f"/api/files/{row.uuid}/waveform", headers=user_token_headers)

    assert first.status_code == status.HTTP_202_ACCEPTED
    assert second.status_code == status.HTTP_202_ACCEPTED
    assert first.json()["status"] == "generating"
    assert no_decode == [str(row.uuid)]


def test_peaks_come_from_the_stored_waveform(
    client, user_token_headers, normal_user, db_session, no_decode
):
    row = _file(db_session, normal_user, {"waveform_2000": _entry([0, 255])})

    response = client.get(
        f"/api/files/{row.uuid}/waveform/peaks?width=1000&height=100", headers=user_token_headers
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["peaks"] == [0, 100]
    assert body["duration"] == 5.0


def test_peaks_without_a_stored_waveform_queue_generation(
    client, user_token_headers, normal_user, db_session, no_decode
):
    row = _file(db_session, normal_user, None)

    response = client.get(f"/api/files/{row.uuid}/waveform/peaks", headers=user_token_headers)

    assert response.status_code == status.HTTP_202_ACCEPTED
    assert no_decode == [str(row.uuid)]
