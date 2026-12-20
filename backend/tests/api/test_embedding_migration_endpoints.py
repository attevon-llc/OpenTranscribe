"""``/api/embeddings/migration/status``: superuser only, and the shape of what it reports."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.api.endpoints.embeddings import embedding_migration as ep

_URL = "/api/embeddings/migration/status"


@pytest.fixture
def idle_world():
    """The status read with no migration running and nothing stalled."""
    status = {"current_mode": "v4", "v4_document_count": 12}
    with (
        patch(
            "app.tasks.embeddings.embedding_migration_v4_scope.get_migration_status",
            return_value=status,
        ),
        patch.object(ep.EmbeddingModeService, "get_mode_info", return_value={"mode": "v4"}),
        patch.object(ep.migration_progress, "get_status", return_value={"running": False}),
        patch.object(ep.migration_lock, "is_active", return_value=False),
        patch.object(ep, "completed_file_count", return_value=7),
    ):
        yield status


def test_a_login_is_required(client):
    assert client.get(_URL).status_code == 401


def test_an_ordinary_user_is_refused(client, user_token_headers):
    assert client.get(_URL, headers=user_token_headers).status_code == 403


def test_a_plain_admin_is_refused(client, admin_token_headers):
    assert client.get(_URL, headers=admin_token_headers).status_code == 403


def test_a_superuser_gets_mode_progress_and_counts(client, super_admin_token_headers, idle_world):
    response = client.get(_URL, headers=super_admin_token_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode_info"] == {"mode": "v4"}
    assert body["progress"] == {"running": False}
    assert body["transcription_paused"] is False
    assert body["completed_file_count"] == 7
    assert body["stalled"] is False


def test_a_v3_mode_with_v4_documents_and_no_run_reports_stalled(
    client, super_admin_token_headers, idle_world
):
    idle_world.update(current_mode="v3", v4_document_count=5)
    ground = {"stalled": True, "remaining_files": 3}
    with patch.object(ep, "_compute_ground_truth_status", return_value=ground):
        body = client.get(_URL, headers=super_admin_token_headers).json()

    assert body["stalled"] is True and body["stalled_info"] == ground


def test_an_unreadable_ground_truth_is_reported_not_answered_as_not_stalled(
    client, super_admin_token_headers, idle_world
):
    from sqlalchemy.exc import SQLAlchemyError

    idle_world.update(current_mode="v3", v4_document_count=5)
    with patch.object(ep, "_compute_ground_truth_status", side_effect=SQLAlchemyError("down")):
        body = client.get(_URL, headers=super_admin_token_headers).json()

    assert body["stalled"] is False and body["stalled_check_failed"] is True


def test_a_running_migration_is_never_probed_for_a_stall(
    client, super_admin_token_headers, idle_world
):
    idle_world.update(current_mode="v3", v4_document_count=5)
    with (
        patch.object(ep.migration_progress, "get_status", return_value={"running": True}),
        patch.object(ep, "_compute_ground_truth_status") as probe,
    ):
        body = client.get(_URL, headers=super_admin_token_headers).json()

    probe.assert_not_called()
    assert body["stalled"] is False


def test_an_unexpected_failure_is_a_generic_500(client, super_admin_token_headers):
    with patch(
        "app.tasks.embeddings.embedding_migration_v4_scope.get_migration_status",
        side_effect=RuntimeError("secret detail"),
    ):
        response = client.get(_URL, headers=super_admin_token_headers)

    assert response.status_code == 500
    assert "secret detail" not in response.text
