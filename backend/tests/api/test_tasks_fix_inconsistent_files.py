"""``POST /api/tasks/fix-inconsistent-files``: admin-only repair of files whose state disagrees.

Detection and repair are services with their own tests; pinned here is the route: the admin gate,
the counts it reports, and that a failure inside either service is a generic 500 with no detail.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

SERVICES = "app.api.endpoints.jobs.tasks_file_repair"


def test_it_reports_how_many_of_the_inconsistent_files_were_fixed(client, admin_token_headers):
    files = [SimpleNamespace(id=1), SimpleNamespace(id=2), SimpleNamespace(id=3)]
    with (
        patch(
            f"{SERVICES}.task_detection_service.identify_inconsistent_media_files",
            return_value=files,
        ),
        patch(
            f"{SERVICES}.task_recovery_service.fix_inconsistent_media_file",
            side_effect=lambda db, f: f.id != 2,
        ) as fix,
    ):
        response = client.post("/api/tasks/fix-inconsistent-files", headers=admin_token_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "success": True,
        "count": 2,
        "total": 3,
        "message": "Successfully fixed 2 of 3 files",
    }
    assert fix.call_count == 3


def test_it_does_nothing_when_no_file_is_inconsistent(client, admin_token_headers):
    with (
        patch(
            f"{SERVICES}.task_detection_service.identify_inconsistent_media_files", return_value=[]
        ),
        patch(f"{SERVICES}.task_recovery_service.fix_inconsistent_media_file") as fix,
    ):
        response = client.post("/api/tasks/fix-inconsistent-files", headers=admin_token_headers)

    assert response.json()["total"] == 0
    fix.assert_not_called()


def test_a_service_failure_is_a_generic_500(client, admin_token_headers):
    with patch(
        f"{SERVICES}.task_detection_service.identify_inconsistent_media_files",
        side_effect=RuntimeError("secret internal path"),
    ):
        response = client.post("/api/tasks/fix-inconsistent-files", headers=admin_token_headers)

    assert response.status_code == 500
    assert "secret internal path" not in response.text


def test_a_plain_user_is_refused(client, user_token_headers):
    with patch(f"{SERVICES}.task_detection_service.identify_inconsistent_media_files") as detect:
        response = client.post("/api/tasks/fix-inconsistent-files", headers=user_token_headers)

    assert response.status_code == 403
    detect.assert_not_called()
