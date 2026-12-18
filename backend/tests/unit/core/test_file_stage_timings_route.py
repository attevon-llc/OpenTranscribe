"""``GET /api/files/{uuid}/stage-timings``: a file's persisted stage records (issue #1171).

Same gate as every file read: the owner reads, another user gets the 404 of a uuid that does not
exist (#1213), a quarantined file is a 404. Records come back in ``(started_at, id)`` order,
paged by an opaque ``after`` that is the last record's public uuid.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.pipeline_stage_record import PipelineStageRecord

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)


def _file(db, owner, *, quarantined: bool = False) -> MediaFile:
    f = MediaFile(
        uuid=uuid_pkg.uuid4(),
        filename="timing.wav",
        storage_path="",
        content_type="audio/wav",
        file_size=1,
        user_id=owner.id,
        status=FileStatus.COMPLETED,
        is_quarantined=quarantined,
        duration=60.0,
    )
    db.add(f)
    db.commit()
    db.refresh(f)
    return f


def _record(db, f, stage, offset_s, ms, *, outcome="success", source="python", audio=None):
    r = PipelineStageRecord(
        uuid=uuid_pkg.uuid4(),
        task_id="task-1",
        file_id=f.id,
        stage=stage,
        source=source,
        started_at=T0 + timedelta(seconds=offset_s),
        duration_ms=ms,
        outcome=outcome,
        device="gpu" if stage == "asr" else None,
        audio_seconds=audio,
    )
    db.add(r)
    db.commit()
    return r


def _url(f) -> str:
    return f"/api/files/{f.uuid}/stage-timings"


def test_owner_reads_records_in_start_order(client, user_token_headers, normal_user, db_session):
    f = _file(db_session, normal_user)
    _record(db_session, f, "asr", 5, 4000, audio=60.0)
    _record(db_session, f, "queue", 0, 5000, source="engine")
    _record(db_session, f, "diarization", 9, 100, outcome="failure")

    body = client.get(_url(f), headers=user_token_headers).json()

    assert body["file_id"] == str(f.uuid)
    assert [r["stage"] for r in body["records"]] == ["queue", "asr", "diarization"]
    asr = body["records"][1]
    assert asr["duration_ms"] == 4000 and asr["device"] == "gpu"
    assert asr["rtf"] == pytest.approx(15.0)
    assert body["records"][2]["outcome"] == "failure"
    assert "id" not in asr and "file_id" not in asr
    assert body["next_after"] is None


def test_pages_with_the_last_uuid(client, user_token_headers, normal_user, db_session):
    f = _file(db_session, normal_user)
    rows = [_record(db_session, f, "asr", i, 10) for i in range(3)]

    first = client.get(_url(f) + "?limit=2", headers=user_token_headers).json()
    assert [r["uuid"] for r in first["records"]] == [str(r.uuid) for r in rows[:2]]
    assert first["next_after"] == str(rows[1].uuid)

    second = client.get(
        _url(f) + f"?limit=2&after={first['next_after']}", headers=user_token_headers
    ).json()
    assert [r["uuid"] for r in second["records"]] == [str(rows[2].uuid)]
    assert second["next_after"] is None


def test_an_after_from_another_file_is_a_400(client, user_token_headers, normal_user, db_session):
    f, g = _file(db_session, normal_user), _file(db_session, normal_user)
    foreign = _record(db_session, g, "asr", 0, 10)
    assert (
        client.get(_url(f) + f"?after={foreign.uuid}", headers=user_token_headers).status_code
        == 400
    )


def test_another_users_file_is_concealed(client, other_user_auth_headers, normal_user, db_session):
    f = _file(db_session, normal_user)
    _record(db_session, f, "asr", 0, 10)
    hit = client.get(_url(f), headers=other_user_auth_headers)
    missing = client.get(
        f"/api/files/{uuid_pkg.uuid4()}/stage-timings", headers=other_user_auth_headers
    )
    assert hit.status_code == missing.status_code == 404
    assert hit.json() == missing.json()
    assert "records" not in hit.text


def test_a_quarantined_file_is_not_found_for_its_owner(
    client, user_token_headers, normal_user, db_session
):
    f = _file(db_session, normal_user, quarantined=True)
    assert client.get(_url(f), headers=user_token_headers).status_code == 404
