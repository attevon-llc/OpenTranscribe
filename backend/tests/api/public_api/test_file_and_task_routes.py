"""The file, task, usage and account operator routes, held to the public-API standard.

One class of check per route: it answers 401 without a token, 403 to the wrong role, 404 for
another account's object, and its happy path answers the declared response model. The stuck
listing is a list route and pages by an opaque cursor without repeating or skipping a row.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.api.endpoints.files import management
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.schemas.file_management import FileForceDeleteResponse
from app.schemas.file_management import FileRecoveryResponse
from app.schemas.file_management import StuckFilesRecoveryResponse
from app.schemas.file_management import StuckFilesResponse

_UNKNOWN = "00000000-0000-4000-8000-000000000001"
_STUCK = "/api/files/management/stuck"


def _file(db_session, owner, **overrides) -> MediaFile:
    file_uuid = str(uuid.uuid4())
    row = MediaFile(
        uuid=file_uuid,
        filename=f"{file_uuid}.wav",
        title="route test",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=4096,
        status=overrides.pop("status", "completed"),
        is_public=False,
        user_id=owner.id,
        **overrides,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _orphaned(db_session, owner, count: int) -> list[str]:
    """``count`` files the stuck sweep reports (orphaned, no task), as public uuids."""
    return [
        str(
            _file(
                db_session,
                owner,
                status="orphaned",
                upload_time=datetime.now(UTC) - timedelta(hours=9),
            ).uuid
        )
        for _ in range(count)
    ]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", _STUCK),
        ("post", "/api/files/management/cleanup-orphaned"),
        ("post", "/api/files/batch-extract"),
        ("post", f"/api/files/{_UNKNOWN}/recover"),
        ("delete", f"/api/files/{_UNKNOWN}/force"),
        ("get", "/api/tasks/task_1"),
        ("get", "/api/usage/me/daily"),
        ("delete", f"/api/admin/users/{_UNKNOWN}"),
    ],
)
def test_every_route_needs_a_token(client, method, path) -> None:
    assert getattr(client, method)(path).status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/files/management/cleanup-orphaned"),
        ("delete", f"/api/files/{_UNKNOWN}/force"),
        ("delete", f"/api/admin/users/{_UNKNOWN}"),
    ],
)
def test_an_admin_only_route_refuses_a_plain_user(client, user_token_headers, method, path) -> None:
    assert getattr(client, method)(path, headers=user_token_headers).status_code == 403


def test_the_stuck_listing_pages_by_cursor_without_repeat_or_skip(
    client, db_session, normal_user, user_token_headers
) -> None:
    made = set(_orphaned(db_session, normal_user, 5))

    seen: list[str] = []
    cursor = None
    for _ in range(10):
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        response = client.get(_STUCK, params=params, headers=user_token_headers)
        assert response.status_code == 200
        body = StuckFilesResponse.model_validate(response.json())
        assert len(body.stuck_files) <= 2
        seen += [row.uuid for row in body.stuck_files]
        cursor = body.next_cursor
        if cursor is None:
            break

    assert len(seen) == len(set(seen)), "a row was repeated across pages"
    assert made <= set(seen), "a row was skipped across pages"


def test_the_stuck_listing_is_bounded(client, user_token_headers) -> None:
    too_many = client.get(_STUCK, params={"limit": 100000}, headers=user_token_headers)
    assert too_many.status_code == 422


def test_the_stuck_listing_rejects_a_forged_cursor(client, user_token_headers) -> None:
    response = client.get(_STUCK, params={"cursor": "not-a-cursor"}, headers=user_token_headers)
    assert response.status_code == 422


def _every_listed_uuid(client, headers) -> set[str]:
    """Follow ``next_cursor`` to the last page and return every uuid listed."""
    seen: set[str] = set()
    cursor = None
    for _ in range(50):
        params = {"limit": 100, **({"cursor": cursor} if cursor else {})}
        body = client.get(_STUCK, params=params, headers=headers).json()
        seen |= {row["uuid"] for row in body["stuck_files"]}
        cursor = body["next_cursor"]
        if cursor is None:
            return seen
    raise AssertionError("the listing never ended")


def test_the_stuck_listing_hides_another_accounts_file(
    client, db_session, normal_user, other_user, user_token_headers
) -> None:
    mine = _orphaned(db_session, normal_user, 1)[0]
    theirs = _orphaned(db_session, other_user, 1)[0]

    listed = _every_listed_uuid(client, user_token_headers)

    assert mine in listed, "control: the caller's own file must be listed"
    assert theirs not in listed


def test_bulk_recovery_dry_run_answers_its_model(client, admin_token_headers) -> None:
    response = client.post(
        "/api/files/management/cleanup-orphaned",
        params={"dry_run": True},
        headers=admin_token_headers,
    )
    assert response.status_code == 200
    assert StuckFilesRecoveryResponse.model_validate(response.json()).dry_run is True


def test_recover_answers_its_model(
    client, db_session, normal_user, user_token_headers, monkeypatch
) -> None:
    mine = _file(db_session, normal_user, status="orphaned")
    monkeypatch.setattr(management, "recover_stuck_file", lambda _db, _id: True)

    response = client.post(f"/api/files/{mine.uuid}/recover", headers=user_token_headers)

    assert response.status_code == 200
    assert FileRecoveryResponse.model_validate(response.json()).file_id == str(mine.uuid)


def test_recover_another_accounts_file_is_404(
    client, db_session, other_user, user_token_headers
) -> None:
    theirs = _file(db_session, other_user, status="orphaned")
    response = client.post(f"/api/files/{theirs.uuid}/recover", headers=user_token_headers)
    assert response.status_code == 404


def test_force_delete_answers_its_model(
    client, db_session, admin_user, admin_token_headers
) -> None:
    mine = _file(db_session, admin_user)
    response = client.delete(f"/api/files/{mine.uuid}/force", headers=admin_token_headers)
    assert response.status_code == 200
    assert FileForceDeleteResponse.model_validate(response.json()).file_uuid == str(mine.uuid)


def test_force_delete_of_an_unknown_file_is_404(client, admin_token_headers) -> None:
    response = client.delete(f"/api/files/{uuid.uuid4()}/force", headers=admin_token_headers)
    assert response.status_code == 404


def test_batch_extract_never_acts_on_another_accounts_file(
    client, db_session, other_user, user_token_headers
) -> None:
    theirs = _file(db_session, other_user)
    response = client.post(
        "/api/files/batch-extract",
        json={"file_uuids": [str(theirs.uuid)]},
        headers=user_token_headers,
    )
    assert response.status_code == 400
    assert str(theirs.uuid) not in response.text


def test_task_status_answers_for_the_owner_and_404_for_another_account(
    client, db_session, normal_user, other_user, user_token_headers
) -> None:
    mine = _file(db_session, normal_user)
    theirs = _file(db_session, other_user)

    own = client.get(f"/api/tasks/task_{mine.uuid}", headers=user_token_headers)
    foreign = client.get(f"/api/tasks/task_{theirs.uuid}", headers=user_token_headers)

    assert own.status_code == 200
    assert own.json()["id"] == f"task_{mine.uuid}"
    assert foreign.status_code == 404


def test_task_status_rejects_a_malformed_id(client, user_token_headers) -> None:
    assert client.get("/api/tasks/nonsense", headers=user_token_headers).status_code == 400


def test_daily_usage_answers_its_shape(client, user_token_headers) -> None:
    response = client.get("/api/usage/me/daily", params={"days": 7}, headers=user_token_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["window_days"] == 7
    assert isinstance(body["series"], list)
    assert (
        client.get(
            "/api/usage/me/daily", params={"days": 0}, headers=user_token_headers
        ).status_code
        == 422
    )


def test_deleting_an_unknown_user_is_404(client, admin_token_headers) -> None:
    response = client.delete(f"/api/admin/users/{uuid.uuid4()}", headers=admin_token_headers)
    assert response.status_code == 404


def test_a_stuck_listing_changes_no_row(
    client, db_session, normal_user, user_token_headers, monkeypatch
) -> None:
    """A GET only reads: a file whose task succeeded stays as it was, however many times it is listed."""
    from app.services.jobs import stuck_file_recovery

    finished = _file(
        db_session,
        normal_user,
        status="processing",
        active_task_id="finished-task",
        task_last_update=datetime.now(UTC) - timedelta(hours=9),
    )
    db_session.add(
        TranscriptSegment(media_file_id=finished.id, start_time=0.0, end_time=1.0, text="done")
    )
    db_session.commit()
    monkeypatch.setattr(stuck_file_recovery, "celery_task_state", lambda _file: "SUCCESS")

    for _ in range(2):
        response = client.get(_STUCK, params={"limit": 100}, headers=user_token_headers)
        assert response.status_code == 200
        assert str(finished.uuid) not in {row["uuid"] for row in response.json()["stuck_files"]}

    db_session.expire_all()
    db_session.refresh(finished)
    assert finished.status == "processing"
    assert finished.active_task_id == "finished-task"
