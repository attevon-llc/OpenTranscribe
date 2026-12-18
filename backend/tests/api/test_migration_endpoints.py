"""Characterization tests for the two admin migration endpoint modules:

- ``embedding_migration.py``         → ``/api/embeddings/migration/*`` (status)
- ``speaker_attribute_migration.py`` → ``/api/speaker-attributes/migration/*``

All routes are guarded by ``get_current_active_superuser``, which requires the
``super_admin`` role (role is the authorization source of truth; ``is_superuser``
is its derived mirror). Non-super_admin → 403 "Not enough permissions -
super_admin required"; the ``super_admin_user`` fixture passes, a plain ``admin``
does not.

Celery dispatch is no-opped by the conftest ``_skip_celery_dispatch`` fixture:
``task.delay(...)`` returns a fake ``AsyncResult`` with ``id == "test-task-id"``.
The attribute ``/start`` test asserts that fake envelope is surfaced.

The migration lock and progress records live in Redis, which is not reachable under tests
(``SKIP_REDIS``). The ``migration_state_store`` fixture stands an in-memory store in for it, so
the dispatch path is deterministic and ``/stop`` reports the not-running path.
"""

from __future__ import annotations

import os

import pytest
from fastapi import status

pytestmark = pytest.mark.usefixtures("migration_state_store")

# Mirrors conftest's stack detection: False on the dev host (OpenSearch reachable
# on localhost:5180), True on bare CI runners — both response shapes are pinned.
_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

FAKE_TASK_ID = "test-task-id"  # from conftest _skip_celery_dispatch

EMBEDDING = "/api/embeddings/migration"
ATTRIBUTE = "/api/speaker-attributes/migration"


# ---------------------------------------------------------------------------
# Superuser auth gate — shared by both modules
# ---------------------------------------------------------------------------

# (method, path) tuples covering one representative route per module's verbs.
_GATED_GET = [
    f"{EMBEDDING}/status",
    f"{ATTRIBUTE}/status",
]
_GATED_POST = [
    f"{ATTRIBUTE}/start",
    f"{ATTRIBUTE}/stop",
]


@pytest.mark.parametrize("path", _GATED_GET)
def test_get_routes_unauthorized(client, path):
    assert client.get(path).status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize("path", _GATED_POST)
def test_post_routes_unauthorized(client, path):
    assert client.post(path).status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize("path", _GATED_GET)
def test_get_routes_non_superuser_forbidden(client, user_token_headers, path):
    response = client.get(path, headers=user_token_headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json()["detail"] == "Not enough permissions - super_admin required"


@pytest.mark.parametrize("path", _GATED_POST)
def test_post_routes_non_superuser_forbidden(client, user_token_headers, path):
    response = client.post(path, headers=user_token_headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json()["detail"] == "Not enough permissions - super_admin required"


# ---------------------------------------------------------------------------
# embedding_migration.py
# ---------------------------------------------------------------------------


def test_embedding_status_admin_ok(client, super_admin_token_headers):
    """Status returns 200 with mode/progress fields in BOTH availability states.

    With OpenSearch up, the body carries the index-derived fields. With
    OpenSearch absent the endpoint must degrade — the documented contract is a
    200 carrying ``status: error`` / ``OpenSearch not available`` plus the
    always-present mode/progress/stalled fields, never a 500.
    """
    response = client.get(f"{EMBEDDING}/status", headers=super_admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert "progress" in body
    assert "mode_info" in body
    assert "stalled" in body
    if _OPENSEARCH_ABSENT:
        assert body["status"] == "error"
        assert body["message"] == "OpenSearch not available"
    else:
        assert "current_mode" in body
        assert "v4_document_count" in body


# ---------------------------------------------------------------------------
# speaker_attribute_migration.py
# ---------------------------------------------------------------------------


def test_attribute_status_admin_ok(client, super_admin_token_headers):
    """Attribute status returns file counts + progress (DB-backed counts)."""
    response = client.get(f"{ATTRIBUTE}/status", headers=super_admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert "total_files" in body
    assert "pending_files" in body
    assert "progress" in body


def test_attribute_start_dispatches_fake_task(client, super_admin_token_headers):
    """Start dispatches the attribute migration task → fake id."""
    response = client.post(f"{ATTRIBUTE}/start", headers=super_admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["status"] == "started"
    assert body["task_id"] == FAKE_TASK_ID


def test_attribute_stop_not_running(client, super_admin_token_headers):
    response = client.post(f"{ATTRIBUTE}/stop", headers=super_admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["status"] == "not_running"
