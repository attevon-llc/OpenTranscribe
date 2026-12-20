"""``/api/search/rebuild`` actions: who may call them and which run states each one refuses."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

from app.services.search import chunk_rebuild_run as runs

_MODULE = "app.api.endpoints.search.search_rebuild"
_ACTIONS = [
    ("get", "/api/search/rebuild"),
    ("post", "/api/search/rebuild"),
    ("post", "/api/search/rebuild/cancel"),
    ("post", "/api/search/rebuild/rollback"),
    ("post", "/api/search/rebuild/finish"),
]


def _run(state: str, kind: str = runs.RUN_KIND_REBUILD):
    return SimpleNamespace(run_id="run-1", state=state, kind=kind, source_index="chunks_v1")


@pytest.mark.parametrize(("method", "path"), _ACTIONS)
def test_every_action_needs_a_login(client, method, path):
    assert getattr(client, method)(path).status_code == 401


@pytest.mark.parametrize(("method", "path"), _ACTIONS)
def test_an_ordinary_user_is_refused_every_action(client, user_token_headers, method, path):
    assert getattr(client, method)(path, headers=user_token_headers).status_code == 403


@pytest.mark.parametrize("path", ["cancel", "rollback", "finish"])
def test_an_action_with_no_active_run_is_a_409(client, admin_token_headers, path):
    with patch(f"{_MODULE}.runs.active_run", return_value=None):
        response = client.post(f"/api/search/rebuild/{path}", headers=admin_token_headers)

    assert response.status_code == 409
    assert response.json()["detail"] == "No search index rebuild is in that state."


def test_a_tenant_move_run_is_not_a_rebuild_to_cancel(client, admin_token_headers):
    run = _run("building", kind=runs.RUN_KIND_TENANT_MOVE)
    with (
        patch(f"{_MODULE}.runs.active_run", return_value=run),
        patch(f"{_MODULE}.chunk_rebuild.cancel") as cancel,
    ):
        response = client.post("/api/search/rebuild/cancel", headers=admin_token_headers)

    assert response.status_code == 409
    cancel.assert_not_called()


def test_cancel_stops_a_building_run(client, admin_token_headers):
    run = _run("building")
    with (
        patch(f"{_MODULE}.runs.active_run", return_value=run),
        patch(f"{_MODULE}.chunk_rebuild.cancel") as cancel,
    ):
        response = client.post("/api/search/rebuild/cancel", headers=admin_token_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "cancelled", "run_id": "run-1"}
    cancel.assert_called_once_with(run)


@pytest.mark.parametrize("path", ["rollback", "finish"])
def test_a_building_run_cannot_be_rolled_back_or_finished(client, admin_token_headers, path):
    with patch(f"{_MODULE}.runs.active_run", return_value=_run("building")):
        response = client.post(f"/api/search/rebuild/{path}", headers=admin_token_headers)

    assert response.status_code == 409


def test_a_swapped_run_cannot_be_cancelled(client, admin_token_headers):
    with patch(f"{_MODULE}.runs.active_run", return_value=_run("swapped")):
        response = client.post("/api/search/rebuild/cancel", headers=admin_token_headers)

    assert response.status_code == 409


def test_cancel_reports_an_unreadable_cluster_as_503(client, admin_token_headers):
    with (
        patch(f"{_MODULE}.runs.active_run", return_value=_run("building")),
        patch(
            f"{_MODULE}.chunk_rebuild.cancel",
            side_effect=OpenSearchConnectionError("N/A", "x", None),
        ),
    ):
        response = client.post("/api/search/rebuild/cancel", headers=admin_token_headers)

    assert response.status_code == 503


def test_rollback_queues_the_task_for_a_swapped_run(client, admin_token_headers):
    with (
        patch(f"{_MODULE}.runs.active_run", return_value=_run("swapped")),
        patch("app.tasks.search.chunk_rebuild_task.rollback_chunk_rebuild_task.delay") as delay,
    ):
        delay.return_value = SimpleNamespace(id="task-9")
        response = client.post("/api/search/rebuild/rollback", headers=admin_token_headers)

    assert response.status_code == 202
    assert response.json() == {"status": "queued", "run_id": "run-1", "task_id": "task-9"}
    delay.assert_called_once_with("run-1")


def test_rollback_hides_the_broker_error_text(client, admin_token_headers):
    with (
        patch(f"{_MODULE}.runs.active_run", return_value=_run("swapped")),
        patch(
            "app.tasks.search.chunk_rebuild_task.rollback_chunk_rebuild_task.delay",
            side_effect=RuntimeError("redis://:hunter2@broker:6379"),
        ),
    ):
        response = client.post("/api/search/rebuild/rollback", headers=admin_token_headers)

    assert response.status_code == 503
    assert "hunter2" not in response.text


def test_finish_retires_the_previous_index_for_a_swapped_run(
    client, admin_token_headers, admin_user
):
    with (
        patch(f"{_MODULE}.runs.active_run", return_value=_run("swapped")),
        patch(f"{_MODULE}.chunk_rebuild.retire_previous") as retire,
    ):
        response = client.post("/api/search/rebuild/finish", headers=admin_token_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "retired", "index": "chunks_v1"}
    assert retire.call_args.kwargs["actor"] == admin_user.id


def test_a_copy_rebuild_refuses_a_model_name(client, admin_token_headers):
    response = client.post(
        "/api/search/rebuild",
        json={"strategy": "copy", "model_name": "other"},
        headers=admin_token_headers,
    )

    assert response.status_code == 400


def test_a_copy_rebuild_refuses_while_a_run_is_active(client, admin_token_headers):
    with patch(f"{_MODULE}.runs.active_run_id", return_value="run-1"):
        response = client.post(
            "/api/search/rebuild", json={"strategy": "copy"}, headers=admin_token_headers
        )

    assert response.status_code == 409


def test_a_copy_rebuild_queues_with_the_current_model(client, admin_token_headers):
    with (
        patch(f"{_MODULE}.runs.active_run_id", return_value=None),
        patch("app.services.search.settings_service.get_search_embedding_model", return_value="m1"),
        patch("app.services.search.model_switch.validate_switch", return_value="ml-1"),
        patch("app.tasks.search.chunk_rebuild_task.start_chunk_rebuild_task.delay") as delay,
    ):
        delay.return_value = SimpleNamespace(id="t-1")
        response = client.post(
            "/api/search/rebuild", json={"strategy": "copy"}, headers=admin_token_headers
        )

    assert response.status_code == 202, response.text
    assert response.json() == {"model_name": "m1", "kind": "copy", "rebuild_task_id": "t-1"}
    assert delay.call_args.kwargs["kind"] == runs.RUN_KIND_COPY
