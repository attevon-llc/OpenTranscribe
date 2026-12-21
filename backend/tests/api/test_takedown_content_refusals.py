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
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import status

from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment

TAKEDOWN = "file_under_takedown"


@pytest.fixture(autouse=True)
def _object_store(monkeypatch) -> list[str]:
    """The same object store whether or not the run has a real one (``SKIP_S3``).

    The file's media is present, a part URL signs, the presigned completion finds no object
    (400) and an upload's bytes are recorded here instead of written, so every outcome below
    is the route's own and no test object lands in a real store.
    """
    from fastapi import HTTPException

    from app.api.endpoints.files import complete_upload
    from app.api.endpoints.files import upload
    from app.services.files import multipart_upload
    from app.services.jobs import file_retry

    def _absent(*_args: Any, **_kwargs: Any) -> int:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="no object (test)")

    def _signed(object_name: str, upload_id: str, numbers: list[int]):
        return {n: f"/signed/{object_name}?part={n}&upload={upload_id}" for n in numbers}, 3600

    written: list[str] = []
    monkeypatch.setattr(complete_upload, "_verify_object_landed", _absent)
    monkeypatch.setattr(file_retry, "media_object_is_resolvable", lambda _file: True)
    monkeypatch.setattr(multipart_upload, "presign_parts", _signed)
    monkeypatch.setattr(
        upload, "upload_file_tuned", lambda **kwargs: written.append(kwargs["object_name"])
    )
    return written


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
    "recover": lambda c, h, f: c.post(f"/api/files/{f.uuid}/recover", headers=h),
    "summarize": lambda c, h, f: c.post(f"/api/files/{f.uuid}/summarize", headers=h, json={}),
    "retry summary": lambda c, h, f: c.post(f"/api/files/{f.uuid}/retry-summary", headers=h),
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


#: What each route answers for the same file when it is NOT under takedown: the route went on
#: to its own work (or its own, different refusal), so the takedown refusal is the only change.
CONTROL_STATUS: dict[str, int] = {
    "full reprocess": status.HTTP_200_OK,
    "selective reprocess": status.HTTP_200_OK,
    "user retry": status.HTTP_200_OK,
    "admin retry": status.HTTP_200_OK,
    "recover": status.HTTP_200_OK,
    "upload onto the row": status.HTTP_200_OK,
    "multipart parts": status.HTTP_200_OK,
    # The stubbed storage phase: the takedown check is behind it.
    "complete upload": status.HTTP_400_BAD_REQUEST,
    # The file is in ERROR, so it has no transcript to summarize.
    "retry summary": status.HTTP_400_BAD_REQUEST,
    # No LLM provider is configured here.
    "summarize": status.HTTP_503_SERVICE_UNAVAILABLE,
}


@pytest.fixture(autouse=True)
def dispatched(monkeypatch, db_session) -> list[str]:
    """Pipeline dispatches the routes reach, recorded instead of sent to a broker.

    The retry door reads the file in a session of its own: it is pointed at the test's.
    """
    import contextlib

    from app.services.jobs.task_recovery_service import TaskRecoveryService

    @contextlib.contextmanager
    def _bridged():
        yield db_session

    monkeypatch.setattr(TaskRecoveryService, "_session_scope", staticmethod(_bridged))
    calls: list[str] = []

    def _dispatch(file_uuid: str, **_options: Any) -> str:
        calls.append(file_uuid)
        return "run"

    monkeypatch.setattr(
        "app.services.transcription.pipeline_dispatch.dispatch_transcription_pipeline", _dispatch
    )
    return calls


def test_every_route_has_a_control_status():
    assert set(CONTROL_STATUS) == set(ROUTES)


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_a_content_action_on_a_file_under_takedown_is_a_409_and_keeps_the_transcript(
    route, client, admin_token_headers, admin_user, db_session, dispatched, _object_store
):
    media_file = _file(db_session, admin_user, quarantined=True)
    file_id = int(media_file.id)

    response = ROUTES[route](client, admin_token_headers, media_file)

    assert _refused(response), response.text
    assert dispatched == []
    assert _object_store == []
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

    assert response.status_code == CONTROL_STATUS[route], response.text
    assert not _refused(response)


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
    assert (row["success"], row.get("error")) == (True, None)


@pytest.mark.parametrize("quarantined", [True, False])
def test_batch_topic_extraction_never_sends_a_file_under_takedown_to_the_llm(
    quarantined, client, admin_token_headers, admin_user, db_session, monkeypatch
):
    """The platform admin is exempt from quarantine concealment, so the batch route reaches a
    quarantined file; it is skipped like a file the caller may not edit."""
    from app.api.endpoints.summaries import topics
    from app.tasks.summaries import topic_extraction

    monkeypatch.setattr(
        topics.TopicExtractionService, "create_from_settings", lambda **_kw: object()
    )
    queued: list[list[str]] = []

    def _delay(**kwargs: Any) -> SimpleNamespace:
        queued.append(list(kwargs["file_uuids"]))
        return SimpleNamespace(id="t")

    monkeypatch.setattr(topic_extraction.batch_extract_topics_task, "delay", _delay)
    media_file = _file(db_session, admin_user, quarantined=quarantined, file_status="completed")

    response = client.post(
        "/api/files/batch-extract",
        headers=admin_token_headers,
        json={"file_uuids": [str(media_file.uuid)]},
    )

    if quarantined:
        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.text
        assert queued == []
    else:
        assert response.status_code == status.HTTP_202_ACCEPTED, response.text
        assert queued == [[str(media_file.uuid)]]
