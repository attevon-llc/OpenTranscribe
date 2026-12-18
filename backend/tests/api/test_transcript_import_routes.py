"""``/api/imports``: what the dialog may send, what is refused, and what the worker writes.

Postgres is the real savepoint session. Redis staging is an in-memory dict (the test host has no
Redis) and Celery's dispatch is recorded rather than run, so the task body is exercised
directly: the route and the worker are two halves with one seam, the staged bytes.
"""

from __future__ import annotations

import contextlib
import json
import uuid as uuid_pkg
from pathlib import Path

import pytest
from fastapi import status

from app.core.config import settings
from app.core.enums import FileStatus
from app.core.media_origin import IMPORTED_CONTENT_TYPE
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.services.transcript_import import staging
from app.tasks.transcript_import import transcript_import_task

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "transcript_import"
SRT = (FIXTURES / "meeting.srt").read_bytes()
VTT = (FIXTURES / "meeting.vtt").read_bytes()


@pytest.fixture(autouse=True)
def fake_staging(monkeypatch):
    store: dict[str, bytes] = {}
    monkeypatch.setattr(staging, "stage", lambda key, data: store.__setitem__(key, data))
    monkeypatch.setattr(staging, "read", store.get)
    monkeypatch.setattr(staging, "discard", lambda key: store.pop(key, None))
    return store


@pytest.fixture(autouse=True)
def worker_session(monkeypatch, db_session):
    """The task opens its own session; bridge it to the test's savepoint-isolated one."""

    @contextlib.contextmanager
    def bridged():
        yield db_session
        db_session.commit()

    monkeypatch.setattr(transcript_import_task, "session_scope", bridged)


@pytest.fixture
def queued(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(
        transcript_import_task.ingest_transcript_task,
        "delay",
        lambda *args: calls.append(args),
    )
    return calls


@pytest.fixture
def enrichment(monkeypatch):
    calls: list[dict] = []
    from app.tasks.transcription import enrich

    monkeypatch.setattr(
        enrich.enrich_and_dispatch,
        "delay",
        lambda *args, **kwargs: calls.append({"args": args, **kwargs}),
    )
    monkeypatch.setattr(
        "app.services.notifications.file_created_event.send_ws_event_for_file", lambda *a, **k: True
    )
    return calls


def post(client, headers, data: bytes, *, filename="meeting.srt", **form):
    form.setdefault("format", "srt")
    return client.post(
        "/api/imports/transcript",
        headers=headers,
        files={"file": (filename, data, "application/octet-stream")},
        data={k: str(v) for k, v in form.items()},
    )


def run_task(accepted: dict, queued_call: tuple):
    import_uuid, file_uuid, user_id, org_id, payload = queued_call
    assert (import_uuid, file_uuid) == (accepted["import_uuid"], accepted["file_uuid"])
    return transcript_import_task.ingest_transcript_task.apply(
        args=[import_uuid, file_uuid, user_id, org_id, payload]
    ).get()


# --- GET /formats ------------------------------------------------------------------------


def test_formats_describe_every_parser_and_the_size_limit(client, user_token_headers):
    response = client.get("/api/imports/formats", headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert [f["token"] for f in body["formats"]] == ["srt", "vtt", "sbv", "ot_json"]
    assert {f["token"]: f["extensions"] for f in body["formats"]}["ot_json"] == [".json"]
    assert body["max_bytes"] == settings.TRANSCRIPT_IMPORT_MAX_BYTES


def test_formats_need_a_session(client):
    assert client.get("/api/imports/formats").status_code == status.HTTP_401_UNAUTHORIZED


# --- POST /transcript: the refusals, each with the file left unwritten --------------------


def test_a_good_file_is_accepted_with_what_parsing_found_and_nothing_is_written_yet(
    client, user_token_headers, queued, db_session
):
    response = post(client, user_token_headers, SRT, speaker_prefix_names="true")

    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    body = response.json()
    assert body["segment_count"] == 3
    assert body["speaker_count"] == 2
    assert body["speakers"] == ["Alice", "Bob"]
    assert body["duration_seconds"] == 8.0
    assert len(queued) == 1
    assert (
        db_session.query(MediaFile).filter(MediaFile.uuid == body["file_uuid"]).first() is None
    ), "the row appears when the worker writes it, not before"


def test_the_speaker_count_makes_a_one_speaker_meeting_visible(client, user_token_headers, queued):
    without_names = post(client, user_token_headers, SRT).json()
    assert without_names["speaker_count"] == 1 and without_names["speakers"] == ["Speaker"]


def test_the_format_is_required_not_guessed(client, user_token_headers, queued):
    response = client.post(
        "/api/imports/transcript",
        headers=user_token_headers,
        files={"file": ("meeting.srt", SRT, "text/plain")},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert queued == []


@pytest.mark.parametrize(
    ("fields", "needle"),
    [
        ({"format": "docx"}, "unknown_format"),
        ({"language": "zz"}, "unsupported_language"),
    ],
)
def test_an_unknown_format_or_language_is_a_422(client, user_token_headers, queued, fields, needle):
    response = post(client, user_token_headers, SRT, **fields)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert response.json()["detail"]["reason_code"] == needle
    assert queued == []


def test_a_file_that_is_not_the_declared_format_is_refused_without_echoing_it(
    client, user_token_headers, queued, fake_staging
):
    secret = b'{"patient": "Jane Roe, 12 Elm Street"}'
    response = post(client, user_token_headers, secret, format="srt")

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "Jane Roe" not in response.text
    assert queued == [] and fake_staging == {}, "nothing staged for a refused file"


def test_an_empty_file_is_refused(client, user_token_headers, queued):
    response = post(client, user_token_headers, b"  \n", format="srt")
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert response.json()["detail"]["reason_code"] == "empty_file"


def test_a_file_over_the_limit_is_413_before_it_is_parsed(
    client, user_token_headers, queued, monkeypatch
):
    monkeypatch.setattr(settings, "TRANSCRIPT_IMPORT_MAX_BYTES", 2048)
    response = post(client, user_token_headers, SRT + b" " * 4096)
    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    assert response.json()["detail"]["reason_code"] == "too_large"
    assert queued == []


def test_a_file_just_under_the_limit_is_accepted(client, user_token_headers, queued, monkeypatch):
    """Control for the 413 above: the boundary is the size, not the route."""
    monkeypatch.setattr(settings, "TRANSCRIPT_IMPORT_MAX_BYTES", len(SRT) + 1024)
    assert post(client, user_token_headers, SRT).status_code == status.HTTP_202_ACCEPTED


def test_a_broker_that_is_down_is_a_503_and_leaves_nothing_staged(
    client, user_token_headers, monkeypatch, fake_staging
):
    def refuse(*args):
        raise ConnectionError("broker down")

    monkeypatch.setattr(transcript_import_task.ingest_transcript_task, "delay", refuse)
    response = post(client, user_token_headers, SRT)
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert fake_staging == {}


# --- the worker: what is written ---------------------------------------------------------


def test_the_worker_writes_a_completed_media_less_file_and_dispatches_text_only_enrichment(
    client, user_token_headers, normal_user, queued, enrichment, db_session
):
    accepted = post(
        client,
        user_token_headers,
        VTT,
        filename="2024-03-15 standup.vtt",
        format="vtt",
        language="en",
    ).json()

    result = run_task(accepted, queued[0])

    assert result["status"] == "imported"
    db_session.expire_all()
    media = db_session.query(MediaFile).filter(MediaFile.uuid == accepted["file_uuid"]).one()
    assert media.status == FileStatus.COMPLETED
    assert media.source_kind == "import"
    assert media.content_type == IMPORTED_CONTENT_TYPE
    assert media.storage_path == f"no-media/user_{normal_user.id}/file_{media.id}.imported"
    assert media.file_size == 0
    assert media.completed_at is None, "the recovery sweep must not adopt an import"
    assert media.language == "en"
    assert media.title == "2024-03-15 standup"
    assert media.metadata_important["import"]["source_format"] == "vtt"
    speakers = db_session.query(Speaker).filter(Speaker.media_file_id == media.id).all()
    assert {s.name for s in speakers} == {"Alice", "Bob"}
    assert all(s.verified is False and s.profile_id is None for s in speakers)
    assert (
        db_session.query(TranscriptSegment)
        .filter(TranscriptSegment.media_file_id == media.id)
        .count()
        == accepted["segment_count"]
    )
    assert len(enrichment) == 1
    assert enrichment[0]["media"] is False
    assert enrichment[0]["args"][:2] == (media.id, str(media.uuid))


def test_the_date_in_the_file_name_is_found_and_a_typed_date_wins_and_is_locked(
    client, user_token_headers, queued, enrichment, db_session
):
    named = post(client, user_token_headers, SRT, filename="standup-2024-03-15.srt").json()
    typed = post(
        client,
        user_token_headers,
        SRT,
        filename="standup-2024-03-15.srt",
        recorded_date="2023-12-01",
    ).json()
    run_task(named, queued[0])
    run_task(typed, queued[1])

    db_session.expire_all()
    from_name = db_session.query(MediaFile).filter(MediaFile.uuid == named["file_uuid"]).one()
    from_form = db_session.query(MediaFile).filter(MediaFile.uuid == typed["file_uuid"]).one()
    assert from_name.recorded_date.date().isoformat() == "2024-03-15"
    assert from_name.recorded_date_source == "filename"
    assert from_form.recorded_date.date().isoformat() == "2023-12-01"
    assert from_form.recorded_date_source == "manual" and from_form.recorded_date_locked is True


def test_a_summary_off_import_disables_the_summary_and_keeps_the_rest(
    client, user_token_headers, queued, enrichment, db_session
):
    accepted = post(client, user_token_headers, SRT, run_summary="false").json()
    run_task(accepted, queued[0])

    db_session.expire_all()
    media = db_session.query(MediaFile).filter(MediaFile.uuid == accepted["file_uuid"]).one()
    assert media.summary_status == "disabled"
    assert enrichment[0]["downstream_tasks"] is None, (
        "topics etc. still follow the owner's settings"
    )


def test_a_retried_task_rewrites_the_same_rows(
    client, user_token_headers, queued, enrichment, db_session
):
    accepted = post(client, user_token_headers, SRT).json()
    run_task(accepted, queued[0])
    staged_again = staging.read
    assert staged_again(accepted["import_uuid"]) is None, "discarded after success"

    from app.services.transcript_import import service as import_service

    request = import_service.ImportRequest.from_payload(queued[0][4])
    doc = import_service.parse_import(SRT, request, meeting_id=accepted["file_uuid"])
    again = import_service.write_import(
        db_session,
        doc,
        file_uuid=uuid_pkg.UUID(accepted["file_uuid"]),
        user_id=queued[0][2],
        organization_id=None,
        request=request,
    )
    db_session.commit()

    assert again.segment_count == accepted["segment_count"]
    assert db_session.query(MediaFile).filter(MediaFile.uuid == accepted["file_uuid"]).count() == 1
    assert (
        db_session.query(TranscriptSegment)
        .filter(TranscriptSegment.media_file_id == again.file_id)
        .count()
        == accepted["segment_count"]
    )


def test_expired_staging_is_reported_and_writes_nothing(
    client, user_token_headers, queued, db_session, monkeypatch, fake_staging
):
    sent: list[tuple] = []

    def record(*args):
        sent.append(args)
        return True

    monkeypatch.setattr(transcript_import_task, "send_ws_event", record)
    accepted = post(client, user_token_headers, SRT).json()
    fake_staging.clear()  # the TTL ran out before the worker did

    result = run_task(accepted, queued[0])

    assert result == {"status": "failed", "reason": "expired"}
    assert sent and sent[0][1] == transcript_import_task.IMPORT_FAILED_EVENT
    assert "expired" in sent[0][2]["message"]
    assert (
        db_session.query(MediaFile).filter(MediaFile.uuid == accepted["file_uuid"]).first() is None
    )


def test_json_export_v2_survives_a_round_trip_through_import(
    client, user_token_headers, normal_user, queued, enrichment, db_session
):
    source = _seed_exported_file(db_session, normal_user)
    exported = client.get(
        f"/api/files/{source.uuid}/export", headers=user_token_headers, params={"format": "json"}
    )
    assert exported.status_code == status.HTTP_200_OK, exported.text

    accepted = post(
        client, user_token_headers, exported.content, filename="standup.json", format="ot_json"
    ).json()
    run_task(accepted, queued[0])
    again = client.get(
        f"/api/files/{accepted['file_uuid']}/export",
        headers=user_token_headers,
        params={"format": "json"},
    )
    assert again.status_code == status.HTTP_200_OK, again.text

    before, after = json.loads(exported.text), json.loads(again.text)
    # Present, not only equal: each of these is a place a lossy reader would have dropped data.
    assert after["segments"][0]["words"] == before["segments"][0]["words"] != []
    assert "words" not in after["segments"][1]
    assert after["speakers"] == before["speakers"]
    assert any(s["display_name"] == "Sarah Chen" for s in after["speakers"])
    assert [
        (s["start_time"], s["end_time"], s["text"], s["speaker"]) for s in after["segments"]
    ] == [(s["start_time"], s["end_time"], s["text"], s["speaker"]) for s in before["segments"]]
    assert [s["speaker_key"] for s in after["segments"]] == [
        s["speaker_key"] for s in before["segments"]
    ]
    assert after["file"]["language"] == before["file"]["language"] == "en"
    assert after["file"]["recorded_date"] == before["file"]["recorded_date"] == "2024-03-15"
    assert after["file"]["recorded_date_source"] == before["file"]["recorded_date_source"]
    assert after["file"]["title"] == before["file"]["title"] == "Weekly standup"
    assert before["summary"]["template"] is not None
    assert after["summary"]["template"] == before["summary"]["template"]
    assert after["summary"]["data"] == before["summary"]["data"]
    assert after["file"]["duration"] == before["file"]["duration"]
    # The file brought its own summary, so no LLM call may replace it: analytics only.
    assert enrichment[0]["downstream_tasks"] == ["analytics"]


def test_a_derived_source_in_the_file_is_kept_in_the_evidence_of_the_stored_date(
    client, user_token_headers, normal_user, queued, enrichment, db_session
):
    """An import cannot re-derive the date, so the stated one is stored as the user's (locked,
    manual) and the exporting server's own source stays visible in the candidate's evidence."""
    source = _seed_exported_file(db_session, normal_user)
    exported = json.loads(
        client.get(
            f"/api/files/{source.uuid}/export",
            headers=user_token_headers,
            params={"format": "json"},
        ).text
    )
    exported["file"]["recorded_date_source"] = "filename"

    accepted = post(
        client,
        user_token_headers,
        json.dumps(exported).encode(),
        filename="s.json",
        format="ot_json",
    ).json()
    run_task(accepted, queued[0])

    db_session.expire_all()
    media = db_session.query(MediaFile).filter(MediaFile.uuid == accepted["file_uuid"]).one()
    assert media.recorded_date.date().isoformat() == "2024-03-15"
    assert media.recorded_date_source == "manual" and media.recorded_date_locked is True
    assert "source was: filename" in media.recorded_date_candidates[0]["evidence"]


def _seed_exported_file(db_session, owner) -> MediaFile:
    file_uuid = str(uuid_pkg.uuid4())
    media = MediaFile(
        uuid=file_uuid,
        filename="standup.mp3",
        title="Weekly standup",
        storage_path=f"media/test/{file_uuid}.mp3",
        content_type="audio/mpeg",
        file_size=4096,
        status="completed",
        language="en",
        duration=60.0,
        is_public=False,
        user_id=owner.id,
        redaction_status="done",
        summary_data={
            "bluf": "Ship on Friday.",
            "metadata": {
                "template": {
                    "uuid": "0192a000-0000-7000-8000-000000000001",
                    "name": "Standup",
                    "content_type": "standup",
                    "prompt_text_sha256": "a" * 64,
                }
            },
        },
        recorded_date=None,
    )
    db_session.add(media)
    db_session.commit()
    import datetime as dt

    from app.services.ingest_artifacts.recorded_date_service import set_manual_date

    set_manual_date(media, dt.datetime(2024, 3, 15, tzinfo=dt.UTC), evidence="test")
    sarah = Speaker(
        uuid=uuid_pkg.uuid4(),
        user_id=owner.id,
        media_file_id=media.id,
        name="SPEAKER_00",
        display_name="Sarah Chen",
    )
    other = Speaker(
        uuid=uuid_pkg.uuid4(), user_id=owner.id, media_file_id=media.id, name="SPEAKER_01"
    )
    db_session.add_all([sarah, other])
    db_session.commit()
    db_session.add_all(
        [
            TranscriptSegment(
                uuid=uuid_pkg.uuid4(),
                media_file_id=media.id,
                speaker_id=sarah.id,
                start_time=0.0,
                end_time=4.1,
                text="Good morning everyone.",
                words=[
                    {"word": "Good", "start": 0.0, "end": 0.4},
                    {"word": "morning", "start": 0.5, "end": 1.1},
                    {"word": "everyone.", "start": 1.2, "end": 2.0},
                ],
            ),
            TranscriptSegment(
                uuid=uuid_pkg.uuid4(),
                media_file_id=media.id,
                speaker_id=other.id,
                start_time=4.1,
                end_time=7.0,
                text="Morning.",
            ),
        ]
    )
    db_session.commit()
    db_session.refresh(media)
    return media
