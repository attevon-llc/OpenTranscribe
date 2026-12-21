"""Characterization tests for the file-management endpoints.

Covers ``files/management.py`` (mounted under ``/api/files``):

- ``POST   /api/files/{uuid}/cancel``         (processing cancel, not upload cancel)
- ``POST   /api/files/{uuid}/recover``
- ``DELETE /api/files/{uuid}/force``          (admin only)
- ``GET    /api/files/management/stuck``
- ``POST   /api/files/management/bulk-action``
- ``POST   /api/files/management/cleanup-orphaned`` (admin only; recovers STUCK
  files despite the path — real orphan cleanup is ``POST /admin/data-integrity``)

Celery dispatch is stubbed (``SKIP_CELERY=True``), so the *task-firing* branches
take their "test mode" paths and we assert DB/status transitions and the
response envelope rather than task side effects. Rows are created on the
savepoint-isolated session and roll back at teardown.

Notable behavior pinned here: ``bulk-action`` is resilient — a per-file
authorization failure becomes ``{"success": false, "error": "HTTP_ERROR"}`` in
the result list, NOT a top-level 403 (the overall request is still 200).
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from fastapi import status

from app.models.media import MediaFile
from app.services.access.delete_permissions import DELETE_FORBIDDEN_DETAIL


def _make_file(db_session, owner, *, file_status: str = "completed", **overrides) -> MediaFile:
    file_uuid = str(uuid.uuid4())
    defaults = {
        "uuid": file_uuid,
        "filename": "mgmt_test.wav",
        "title": "mgmt_test",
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


# ---------------------------------------------------------------------------
# POST /api/files/{uuid}/cancel  (cancel ACTIVE PROCESSING)
# ---------------------------------------------------------------------------


def test_cancel_processing_not_processing_400(client, user_token_headers, normal_user, db_session):
    """Cancelling a non-processing file is a 400 with the canonical message."""
    media_file = _make_file(db_session, normal_user, file_status="completed")
    response = client.post(f"/api/files/{media_file.uuid}/cancel", headers=user_token_headers)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["detail"] == "File is not currently processing"


def test_cancel_processing_no_active_task_400(client, user_token_headers, normal_user, db_session):
    """A PROCESSING file with no active_task_id is a distinct 400."""
    media_file = _make_file(db_session, normal_user, file_status="processing", active_task_id=None)
    response = client.post(f"/api/files/{media_file.uuid}/cancel", headers=user_token_headers)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["detail"] == "No active task found for this file"


def test_cancel_processing_answers_with_the_declared_model(
    client, user_token_headers, normal_user, db_session
):
    from app.schemas.media import CancelFileResponse

    media_file = _make_file(
        db_session,
        normal_user,
        file_status="processing",
        active_task_id="44444444-4444-4444-4444-444444444444",
    )
    with patch("app.api.endpoints.files.management.cancel_active_task", return_value=True):
        response = client.post(f"/api/files/{media_file.uuid}/cancel", headers=user_token_headers)
    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert set(body) == set(CancelFileResponse.model_fields)
    assert CancelFileResponse.model_validate(body).file_id == str(media_file.uuid)


def test_cancel_processing_other_user_forbidden(
    client, other_user_auth_headers, normal_user, db_session
):
    media_file = _make_file(db_session, normal_user, file_status="processing")
    response = client.post(f"/api/files/{media_file.uuid}/cancel", headers=other_user_auth_headers)
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "File not found"


# ---------------------------------------------------------------------------
# DELETE /api/files/{uuid}/force  (admin only)
# ---------------------------------------------------------------------------


def test_force_delete_non_admin_403(client, user_token_headers, normal_user, db_session):
    """A non-admin is rejected with the admin-only message BEFORE any lookup."""
    media_file = _make_file(db_session, normal_user)
    response = client.delete(f"/api/files/{media_file.uuid}/force", headers=user_token_headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json()["detail"] == "Only administrators can force delete files"


def test_force_delete_unauthorized(client, normal_user, db_session):
    media_file = _make_file(db_session, normal_user)
    response = client.delete(f"/api/files/{media_file.uuid}/force")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_force_delete_admin_200(client, admin_token_headers, normal_user, db_session):
    """An admin force-deletes any user's file and gets the success envelope."""
    media_file = _make_file(db_session, normal_user, file_status="completed")
    response = client.delete(f"/api/files/{media_file.uuid}/force", headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["file_uuid"] == str(media_file.uuid)


def test_force_delete_admin_cancels_a_live_active_task_200(
    client, admin_token_headers, normal_user, db_session
):
    """``/force`` on a file with a genuinely live ``active_task_id``: the task is told to
    stand down, not left orphaned pointing at a file in the trash. (Since #1101 a plain
    DELETE does the same; see
    ``test_files_crud.py::test_delete_file_with_live_active_task_cancels_it_and_trashes``.)

    Issue #823 changed WHAT that means. This used to assert
    ``revoke(active_task_id, terminate=True)``, which was dead on every pool type:
    ``dispatch.py`` never passes ``task_id=`` to ``apply_async``, so ``active_task_id``
    holds an application uuid4 celery has never seen. The stand-down is now a
    per-run cooperative flag the running task polls, so the assertion is that the
    flag was armed — the thing that actually stops the GPU.
    """
    task_id = "33333333-3333-3333-3333-333333333333"
    media_file = _make_file(
        db_session,
        normal_user,
        file_status="completed",
        active_task_id=task_id,
    )
    with patch("app.core.task_cancellation.request_cancel", return_value=True) as mock_arm:
        response = client.delete(f"/api/files/{media_file.uuid}/force", headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["file_uuid"] == str(media_file.uuid)
    assert mock_arm.call_args.args[0] == task_id


# ---------------------------------------------------------------------------
# GET /api/files/management/stuck
# ---------------------------------------------------------------------------


def test_stuck_files_shape(client, user_token_headers):
    """The stuck-files endpoint returns the list envelope (usually empty)."""
    response = client.get("/api/files/management/stuck", headers=user_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert set(body) >= {"stuck_files", "total_count", "threshold_hours"}
    assert isinstance(body["stuck_files"], list)


def test_stuck_files_unauthorized(client):
    response = client.get("/api/files/management/stuck")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------------
# POST /api/files/management/bulk-action
# ---------------------------------------------------------------------------


def test_bulk_action_unauthorized(client):
    response = client.post(
        "/api/files/management/bulk-action",
        json={"file_uuids": [str(uuid.uuid4())], "action": "delete"},
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_bulk_delete_owner_success(client, user_token_headers, normal_user, db_session):
    """Bulk-deleting an owned file returns a per-file success result."""
    media_file = _make_file(db_session, normal_user, file_status="completed")
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "delete"},
    )
    assert response.status_code == status.HTTP_200_OK
    results = response.json()
    assert len(results) == 1
    assert results[0]["file_uuid"] == str(media_file.uuid)
    assert results[0]["success"] is True


def test_bulk_delete_of_a_running_file_trashes_it_and_destroys_nothing(
    client, user_token_headers, normal_user, db_session
):
    """Any owner's bulk delete of a file with a live task moves it to the trash (#1101).

    Before #1101 a delete destroyed the file, so a live task refused it and ``force`` (admin
    only) was the way through; a non-admin's ``force=true`` had to be ignored. A delete now
    only trashes, which is reversible, so the task is cancelled and nothing is destroyed for
    anyone; ``force`` is no longer read.
    """
    from unittest.mock import patch

    media_file = _make_file(
        db_session,
        normal_user,
        file_status="completed",
        active_task_id="44444444-4444-4444-4444-444444444444",
    )
    with patch("app.core.task_cancellation.request_cancel", return_value=True):
        response = client.post(
            "/api/files/management/bulk-action",
            headers=user_token_headers,
            json={"file_uuids": [str(media_file.uuid)], "action": "delete", "force": True},
        )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()[0]["success"] is True
    db_session.expire_all()
    row = db_session.get(MediaFile, media_file.id)
    assert row is not None, "a bulk delete destroyed the file"
    assert row.deleted_at is not None


def test_bulk_delete_force_by_admin_is_honoured(
    client, admin_token_headers, normal_user, db_session
):
    """Control: an admin's bulk-action ``force=true`` still works as designed."""
    from unittest.mock import patch

    media_file = _make_file(
        db_session,
        normal_user,
        file_status="completed",
        active_task_id="55555555-5555-5555-5555-555555555555",
    )
    with patch("app.core.task_cancellation.request_cancel", return_value=True):
        response = client.post(
            "/api/files/management/bulk-action",
            headers=admin_token_headers,
            json={"file_uuids": [str(media_file.uuid)], "action": "delete", "force": True},
        )
    assert response.status_code == status.HTTP_200_OK
    results = response.json()
    assert results[0]["success"] is True


@pytest.mark.parametrize(
    ("action", "error", "message"),
    # Delete has its own permission rule and reports FORBIDDEN (issue #1103);
    # every other action goes through the generic funnel's HTTP_ERROR.
    [
        ("retry", "HTTP_ERROR", "File not found"),
        ("delete", "FORBIDDEN", DELETE_FORBIDDEN_DETAIL),
    ],
)
def test_bulk_action_other_user_file_is_soft_failure(
    client, other_user_auth_headers, normal_user, db_session, action, error, message
):
    """An authz failure on a single file does NOT 403 the whole request — it's
    a per-file soft failure (success=False) with the permission detail surfaced
    as the message."""
    media_file = _make_file(db_session, normal_user, file_status="completed")
    response = client.post(
        "/api/files/management/bulk-action",
        headers=other_user_auth_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": action},
    )
    assert response.status_code == status.HTTP_200_OK
    result = response.json()[0]
    assert result["success"] is False
    assert result["error"] == error
    assert result["message"] == message


def test_bulk_action_unknown_action(client, user_token_headers, normal_user, db_session):
    """An unrecognized action yields a per-file UNKNOWN_ACTION soft failure."""
    media_file = _make_file(db_session, normal_user, file_status="completed")
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "frobnicate"},
    )
    assert response.status_code == status.HTTP_200_OK
    result = response.json()[0]
    assert result["success"] is False
    assert result["error"] == "UNKNOWN_ACTION"


def test_bulk_action_nonexistent_file_soft_failure(client, user_token_headers):
    """A nonexistent file in the batch is a per-file HTTP_ERROR (404 → soft)."""
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(uuid.uuid4())], "action": "delete"},
    )
    assert response.status_code == status.HTTP_200_OK
    result = response.json()[0]
    assert result["success"] is False
    assert result["error"] == "HTTP_ERROR"
    assert result["message"] == "File not found"


def test_bulk_action_missing_fields_422(client, user_token_headers):
    """file_uuids and action are required on BulkActionRequest."""
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(uuid.uuid4())]},  # missing action
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


# ---------------------------------------------------------------------------
# POST /api/files/management/bulk-action, action="retry" | "reprocess"
#
# These two used to be the retry ceiling's actual bypass: the single-file
# /{uuid}/retry above enforces the admin-tunable ceiling (A3), but the bulk
# "retry" action skipped the status check AND the ceiling entirely, and bulk
# "reprocess" unconditionally reset retry_count to 0 for every caller —
# defeating the ceiling on every future retry of the file too.
# ---------------------------------------------------------------------------


def test_bulk_retry_wrong_status_soft_failure(client, user_token_headers, normal_user, db_session):
    """A COMPLETED file must not be bulk-retried — it used to sail through with
    no status check and `reset_file_for_retry` deletes transcript segments."""
    media_file = _make_file(db_session, normal_user, file_status="completed")
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "retry"},
    )
    assert response.status_code == status.HTTP_200_OK
    result = response.json()[0]
    assert result["success"] is False
    assert result["error"] == "INVALID_STATUS"


def test_bulk_retry_honours_admin_ceiling(client, user_token_headers, normal_user, db_session):
    """A non-admin at/above the admin-tunable ceiling is refused via bulk retry,
    same as the single-file endpoint."""
    from app.services.system import system_settings_service

    system_settings_service.update_retry_config(db_session, max_retries=1)
    media_file = _make_file(db_session, normal_user, file_status="error", retry_count=2)
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "retry"},
    )
    assert response.status_code == status.HTTP_200_OK
    result = response.json()[0]
    assert result["success"] is False
    assert result["error"] == "RETRY_CEILING_REACHED"


def test_bulk_retry_below_ceiling_succeeds(client, user_token_headers, normal_user, db_session):
    """Control: below the ceiling, bulk retry still works."""
    from app.services.system import system_settings_service

    system_settings_service.update_retry_config(db_session, max_retries=5)
    media_file = _make_file(db_session, normal_user, file_status="error", retry_count=1)
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "retry"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()[0]["success"] is True


def test_bulk_retry_reset_retry_count_requires_admin(
    client, user_token_headers, normal_user, db_session
):
    """reset_retry_count used to be accepted from any caller via bulk-action,
    bypassing the ceiling entirely for a non-admin file owner."""
    from app.services.system import system_settings_service

    system_settings_service.update_retry_config(db_session, max_retries=1)
    media_file = _make_file(db_session, normal_user, file_status="error", retry_count=5)
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={
            "file_uuids": [str(media_file.uuid)],
            "action": "retry",
            "reset_retry_count": True,
        },
    )
    assert response.status_code == status.HTTP_200_OK
    result = response.json()[0]
    assert result["success"] is False
    assert result["error"] == "FORBIDDEN"


def test_bulk_retry_reset_retry_count_by_admin_succeeds(
    client, admin_token_headers, admin_user, db_session
):
    """Control: an admin resetting the retry count via bulk-action is still allowed."""
    from app.services.system import system_settings_service

    system_settings_service.update_retry_config(db_session, max_retries=1)
    media_file = _make_file(db_session, admin_user, file_status="error", retry_count=5)
    response = client.post(
        "/api/files/management/bulk-action",
        headers=admin_token_headers,
        json={
            "file_uuids": [str(media_file.uuid)],
            "action": "retry",
            "reset_retry_count": True,
        },
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()[0]["success"] is True


def test_bulk_reprocess_honours_admin_ceiling(client, user_token_headers, normal_user, db_session):
    """Bulk reprocess used to have no ceiling check at all — a non-admin could
    reprocess past the admin-configured limit indefinitely."""
    from app.services.system import system_settings_service

    system_settings_service.update_retry_config(db_session, max_retries=1)
    media_file = _make_file(db_session, normal_user, file_status="error", retry_count=2)
    response = client.post(
        "/api/files/management/bulk-action",
        headers=user_token_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "reprocess"},
    )
    assert response.status_code == status.HTTP_200_OK
    result = response.json()[0]
    assert result["success"] is False
    assert result["error"] == "RETRY_CEILING_REACHED"


def test_bulk_reprocess_never_resets_retry_count(
    client, admin_token_headers, admin_user, db_session
):
    """Bulk reprocess used to unconditionally reset retry_count to 0 for every
    caller (including admins) — defeating the ceiling on every future retry of
    the file, through every route, not just this one. It must increment like
    a normal attempt instead, matching the single-file
    files/reprocess.py::reprocess_file's reset_retry_count=False contract."""
    media_file = _make_file(db_session, admin_user, file_status="error", retry_count=3)
    response = client.post(
        "/api/files/management/bulk-action",
        headers=admin_token_headers,
        json={"file_uuids": [str(media_file.uuid)], "action": "reprocess"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()[0]["success"] is True
    db_session.refresh(media_file)
    assert media_file.retry_count == 4


# ---------------------------------------------------------------------------
# POST /api/files/management/cleanup-orphaned  (admin only)
#
# The path says "orphaned"; the handler recovers STUCK files. The response used
# to advertise a `marked_orphaned` counter that was initialized and never
# incremented, so it reported 0 on every call in every deployment.
# ---------------------------------------------------------------------------


def test_cleanup_orphaned_non_admin_403(client, user_token_headers):
    response = client.post("/api/files/management/cleanup-orphaned", headers=user_token_headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json()["detail"] == "Only administrators can recover stuck files"


def test_cleanup_orphaned_admin_dry_run(client, admin_token_headers):
    """An admin dry-run returns the recovery summary without mutating anything."""
    response = client.post(
        "/api/files/management/cleanup-orphaned",
        headers=admin_token_headers,
        params={"dry_run": True},
    )
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["dry_run"] is True
    assert body["recovered"] == 0
    assert "stuck_files_found" in body


def test_cleanup_orphaned_response_promises_no_orphan_accounting(client, admin_token_headers):
    """The response carries only counters the handler actually maintains.

    ``marked_orphaned`` was dead: nothing in this handler marks a file orphaned
    (that is ``POST /admin/data-integrity``), so the key could only ever report 0
    and an operator reading it concluded there was nothing to clean up.
    """
    response = client.post(
        "/api/files/management/cleanup-orphaned",
        headers=admin_token_headers,
        params={"dry_run": True},
    )
    assert response.status_code == status.HTTP_200_OK
    assert set(response.json()) == {"stuck_files_found", "recovered", "errors", "dry_run"}


def test_cleanup_orphaned_recovers_a_stuck_file(
    client, admin_token_headers, db_session, admin_user
):
    """A non-dry run recovers what the stuck detector found and counts it.

    Pins the endpoint to its real job — ``check_for_stuck_files`` +
    ``recover_stuck_file`` — rather than to the orphan cleanup its name promises.
    """
    media_file = _make_file(db_session, admin_user, file_status="processing")

    def _one_stuck_file(db, stuck_threshold_hours=6):
        return [media_file.id]

    recovered: list[int] = []

    def _recover(db, file_id):
        recovered.append(file_id)
        return True

    with (
        patch("app.api.endpoints.files.management.check_for_stuck_files", _one_stuck_file),
        patch("app.api.endpoints.files.management.recover_stuck_file", _recover),
    ):
        response = client.post(
            "/api/files/management/cleanup-orphaned", headers=admin_token_headers
        )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["stuck_files_found"] == 1
    assert body["recovered"] == 1
    assert body["errors"] == []
    assert recovered == [media_file.id]


def test_cleanup_errors_name_a_file_by_uuid_and_echo_no_exception(
    client, admin_token_headers, admin_user, db_session
):
    """BE-10: a per-file error names the file's uuid, never its integer key, and the raw
    exception text stays in the log (#786)."""
    failed = _make_file(db_session, admin_user, file_status="processing")
    raised = _make_file(db_session, admin_user, file_status="processing")
    ids = {"failed": failed.id, "raised": raised.id}
    uuids = {"failed": str(failed.uuid), "raised": str(raised.uuid)}

    def _recover(db, file_id):
        if file_id == ids["raised"]:
            raise RuntimeError("secret-internal-detail")
        return False

    with (
        patch(
            "app.api.endpoints.files.management.check_for_stuck_files",
            lambda db, stuck_threshold_hours=6: [ids["failed"], ids["raised"]],
        ),
        patch("app.api.endpoints.files.management.recover_stuck_file", _recover),
    ):
        response = client.post(
            "/api/files/management/cleanup-orphaned", headers=admin_token_headers
        )

    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()["errors"] == [
        f"Failed to recover file {uuids['failed']}",
        f"Error processing file {uuids['raised']}",
    ]
    assert "secret-internal-detail" not in response.text


def test_recovering_a_file_under_takedown_is_a_409_not_a_500(
    client, admin_token_headers, admin_user, db_session
):
    """A deliberate refusal (D-046 review S5): only an administrator exempt from quarantine
    concealment reaches it, and it must read as a conflict with a takedown code."""
    media_file = _make_file(
        db_session,
        admin_user,
        file_status="quarantined",
        is_quarantined=True,
        pre_quarantine_status="pending",
    )

    response = client.post(f"/api/files/{media_file.uuid}/recover", headers=admin_token_headers)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"]["error"] == "file_under_takedown"


def test_the_bulk_recover_action_names_a_file_under_takedown(admin_user, db_session):
    from app.api.endpoints.files.bulk_action_handlers import _handle_recover_action

    media_file = _make_file(db_session, admin_user, file_status="quarantined", is_quarantined=True)

    result = _handle_recover_action(db_session, str(media_file.uuid), int(media_file.id))

    assert result.success is False
    assert result.error == "FILE_UNDER_TAKEDOWN"


@pytest.mark.parametrize(
    "method,path_suffix",
    [
        ("post", "cancel"),
        ("post", "recover"),
    ],
)
def test_management_subresources_nonexistent_404(client, user_token_headers, method, path_suffix):
    """Every per-file management action 404s on an unknown UUID via the shared
    ownership helper ('File not found')."""
    fn = getattr(client, method)
    response = fn(f"/api/files/{uuid.uuid4()}/{path_suffix}", headers=user_token_headers)
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "File not found"
