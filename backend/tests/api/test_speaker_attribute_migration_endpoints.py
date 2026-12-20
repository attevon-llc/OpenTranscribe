"""``/api/speaker-attributes/migration``: superuser only; start refuses while one is running."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import PropertyMock
from unittest.mock import patch

import pytest

from app.api.endpoints.embeddings import speaker_attribute_migration as ep

_BASE = "/api/speaker-attributes/migration"
_ROUTES = [("get", "/status"), ("post", "/start"), ("post", "/stop")]


@pytest.mark.parametrize(("method", "suffix"), _ROUTES)
def test_a_login_is_required(client, method, suffix):
    assert getattr(client, method)(_BASE + suffix).status_code == 401


@pytest.mark.parametrize(("method", "suffix"), _ROUTES)
def test_ordinary_users_and_plain_admins_are_refused(
    client, user_token_headers, admin_token_headers, method, suffix
):
    call = getattr(client, method)

    assert call(_BASE + suffix, headers=user_token_headers).status_code == 403
    assert call(_BASE + suffix, headers=admin_token_headers).status_code == 403


def test_status_reports_counts_and_progress(client, super_admin_token_headers):
    counts = SimpleNamespace(total=10, pending=4)
    with (
        patch.object(ep, "attribute_migration_counts", return_value=counts),
        patch.object(
            ep.attribute_migration_progress, "get_status", return_value={"running": False}
        ),
    ):
        response = client.get(f"{_BASE}/status", headers=super_admin_token_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "total_files": 10,
        "pending_files": 4,
        "progress": {"running": False},
    }


def test_start_dispatches_one_task_for_the_caller(
    client, super_admin_token_headers, super_admin_user
):
    with (
        patch.object(ep.attribute_migration_progress, "is_running", return_value=False),
        patch(
            "app.tasks.embeddings.speaker_attribute_migration_task.migrate_speaker_attributes_task.delay"
        ) as delay,
    ):
        delay.return_value = SimpleNamespace(id="task-1")
        response = client.post(f"{_BASE}/start?force=true", headers=super_admin_token_headers)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "started" and response.json()["task_id"] == "task-1"
    delay.assert_called_once_with(user_id=super_admin_user.id, force=True)


def test_start_refuses_while_a_migration_is_running(client, super_admin_token_headers):
    with (
        patch.object(ep.attribute_migration_progress, "is_running", return_value=True),
        patch.object(ep.attribute_migration_progress, "get_status", return_value={"running": True}),
        patch(
            "app.tasks.embeddings.speaker_attribute_migration_task.migrate_speaker_attributes_task.delay"
        ) as delay,
    ):
        response = client.post(f"{_BASE}/start", headers=super_admin_token_headers)

    assert response.json()["status"] == "already_running"
    delay.assert_not_called()


def test_stop_with_nothing_running_stops_nothing(client, super_admin_token_headers):
    with (
        patch.object(ep.attribute_migration_progress, "is_running", return_value=False),
        patch.object(ep.attribute_migration_progress, "force_stop") as stop,
    ):
        response = client.post(f"{_BASE}/stop", headers=super_admin_token_headers)

    assert response.json()["status"] == "not_running"
    stop.assert_not_called()


def test_stop_marks_it_stopped_and_revokes_the_pending_batches(client, super_admin_token_headers):
    progress = ep.attribute_migration_progress
    with (
        patch.object(progress, "is_running", return_value=True),
        patch.object(progress, "force_stop", return_value=True) as stop,
        patch.object(
            type(progress), "redis_client", new_callable=PropertyMock, return_value=object()
        ),
        patch.object(ep, "revoke_batch_tasks", return_value=(3, False)) as revoke,
    ):
        response = client.post(f"{_BASE}/stop", headers=super_admin_token_headers)

    stop.assert_called_once_with()
    assert response.json()["status"] == "stopped"
    assert "3 pending tasks revoked" in response.json()["message"]
    assert revoke.call_args.args[1].endswith(":batch_task_ids")


def test_a_failed_stop_is_reported_as_an_error_status(client, super_admin_token_headers):
    progress = ep.attribute_migration_progress
    with (
        patch.object(progress, "is_running", return_value=True),
        patch.object(progress, "force_stop", return_value=False),
        patch.object(ep, "revoke_batch_tasks", return_value=(0, False)),
        patch.object(ep, "clear_stop_tracker"),
        patch("app.utils.websocket_notify.send_ws_event"),
    ):
        response = client.post(f"{_BASE}/stop", headers=super_admin_token_headers)

    assert response.json()["status"] == "error"
