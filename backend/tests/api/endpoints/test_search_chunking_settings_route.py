"""``/search/chunking``: the admin chunk size, DB-backed (#566). Needs the test database."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

import pytest
from fastapi import status

from app.core.config import settings
from tests.fixtures.state_resets import reset_tenancy_mode_cache

URL = "/api/search/chunking"


@pytest.fixture(autouse=True)
def shared_read_session(monkeypatch, db_session) -> None:
    """``resolve_chunk_params`` opens its own session, which cannot see the request's
    uncommitted write in the test transaction; give it the test's session."""

    @contextlib.contextmanager
    def shared_scope() -> Iterator[object]:
        yield db_session

    monkeypatch.setattr("app.db.session_utils.session_scope", shared_scope)


@pytest.fixture
def single_tenant(monkeypatch) -> Iterator[None]:
    """An admin may write a deployment-wide setting only here; ``test_deployment_ops_gating``
    pins the multi-tenant refusal."""
    monkeypatch.setattr(settings, "TENANCY_MODE", "single")
    reset_tenancy_mode_cache()
    yield
    reset_tenancy_mode_cache()


def test_a_non_admin_cannot_read_or_write_the_chunk_size(client, user_token_headers):
    assert client.get(URL, headers=user_token_headers).status_code == status.HTTP_403_FORBIDDEN
    put = client.put(
        URL, headers=user_token_headers, json={"target_words": 300, "overlap_words": 50}
    )
    assert put.status_code == status.HTTP_403_FORBIDDEN


def test_an_admin_edit_is_stored_and_read_back_with_the_limits(
    client, admin_token_headers, single_tenant
):
    put = client.put(
        URL, headers=admin_token_headers, json={"target_words": 320, "overlap_words": 64}
    )
    assert put.status_code == status.HTTP_200_OK, put.text

    body = client.get(URL, headers=admin_token_headers).json()
    assert (body["target_words"], body["overlap_words"]) == (320, 64)
    assert body["default_target_words"] == 200
    assert body["target_words_min"] <= 320 <= body["target_words_max"]


@pytest.mark.parametrize(
    "payload",
    [
        {"target_words": 10, "overlap_words": 5},
        {"target_words": 5000, "overlap_words": 40},
        {"target_words": 100, "overlap_words": 100},
        {"target_words": 200, "overlap_words": -1},
    ],
)
def test_an_unusable_pair_is_refused_and_changes_nothing(
    client, admin_token_headers, single_tenant, payload
):
    before = client.get(URL, headers=admin_token_headers).json()

    put = client.put(URL, headers=admin_token_headers, json=payload)

    assert put.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    after = client.get(URL, headers=admin_token_headers).json()
    assert (after["target_words"], after["overlap_words"]) == (
        before["target_words"],
        before["overlap_words"],
    )
