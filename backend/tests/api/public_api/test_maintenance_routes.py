"""The operator routes of the maintenance, timing, search-model and engine-settings groups.

Each route is checked for: no token is 401, the wrong role is 403, a happy call whose body parses
as its declared response model, and (for the timing lists) keyset paging that neither repeats nor
skips a row. The routes are the class B verdicts recorded in
``tests/unit/startup/test_route_has_a_caller.py`` and documented in
``docs-site/docs/configuration/api-operator-routes.md``.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi import status
from sqlalchemy import text

from app.api.endpoints.engine_roles.engine_settings import EngineMetricsStatus
from app.api.endpoints.search.search_index_health import RepairIndicesResult
from app.api.endpoints.search.search_models import NeuralModelAction
from app.api.endpoints.system.admin_maintenance import MediaDurationBackfillStarted
from app.api.endpoints.transcription.admin_timing import TimingDetail
from app.api.endpoints.transcription.admin_timing import TimingPage
from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.core.exceptions import ServiceUnavailableError
from app.db.keyset import encode_cursor
from app.models.media import MediaFile
from app.models.pipeline_timing import FilePipelineTiming

_MODEL = next(iter(OPENSEARCH_EMBEDDING_MODELS))
_NEURAL = f"/api/search/models/neural/{_MODEL}"

#: (method, path) of every route here that an administrator, not a plain user, may call.
_ADMIN_ROUTES = [
    ("get", "/api/admin/timing"),
    ("get", "/api/admin/timing-summary/recent"),
    ("get", "/api/admin/timing/some-task"),
    ("post", "/api/search/repair-indices"),
    ("post", f"{_NEURAL}/register"),
    ("post", f"{_NEURAL}/deploy"),
    ("post", f"{_NEURAL}/undeploy"),
]
#: Super administrator only (deployment configuration).
_SUPER_ROUTES = [
    ("post", "/api/admin/media-duration-backfill"),
    ("get", "/api/admin/engine-settings/metrics"),
]


@pytest.mark.parametrize(("method", "path"), _ADMIN_ROUTES + _SUPER_ROUTES)
def test_no_token_is_401(client, method, path):
    assert getattr(client, method)(path).status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize(("method", "path"), _ADMIN_ROUTES + _SUPER_ROUTES)
def test_plain_user_is_403(client, user_token_headers, method, path):
    response = getattr(client, method)(path, headers=user_token_headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.parametrize(("method", "path"), _SUPER_ROUTES)
def test_plain_admin_is_403_on_super_admin_routes(client, admin_token_headers, method, path):
    response = getattr(client, method)(path, headers=admin_token_headers)
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_media_duration_backfill_body_is_its_model(client, super_admin_token_headers):
    response = client.post("/api/admin/media-duration-backfill", headers=super_admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = MediaDurationBackfillStarted.model_validate(response.json())
    assert body.dry_run is True


def test_engine_metrics_body_is_its_model(client, super_admin_token_headers):
    response = client.get("/api/admin/engine-settings/metrics", headers=super_admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    assert EngineMetricsStatus.model_validate(response.json()).metrics_collected is False


class _StandInMLService:
    def find_model_by_name(self, _name):
        return None

    def register_model(self, **_kwargs):
        return "model-id"


def test_register_neural_model_body_is_its_model(client, admin_token_headers):
    with patch(
        "app.services.search.ml_model_service.get_ml_model_service",
        return_value=_StandInMLService(),
    ):
        response = client.post(f"{_NEURAL}/register", headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    assert NeuralModelAction.model_validate(response.json()).status == "registered"


@contextmanager
def _healthy_opensearch():
    class _Client:
        def search(self, **_kwargs):
            return {}

        class indices:
            @staticmethod
            def exists(**_kwargs):
                return True

    with patch("app.services.opensearch_service.opensearch_client", _Client()):
        yield


def test_repair_indices_body_is_its_model(client, admin_token_headers):
    with _healthy_opensearch():
        response = client.post("/api/search/repair-indices", headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    assert RepairIndicesResult.model_validate(response.json()).status == "success"


# ---------------------------------------------------------------- timing


def _file(db_session, owner) -> MediaFile:
    file_uuid = uuid.uuid4()
    media = MediaFile(
        uuid=file_uuid,
        filename="t.wav",
        title="t",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=1,
        status="completed",
        is_public=False,
        user_id=owner.id,
    )
    db_session.add(media)
    db_session.commit()
    return media


def _rows(db_session, owner, count: int, *, same_instant: bool = False) -> list[str]:
    """``count`` timing rows; with ``same_instant`` they tie on ``created_at``."""
    media = _file(db_session, owner)
    base = datetime(2026, 1, 1, tzinfo=UTC)
    ids = []
    for n in range(count):
        task_id = f"page-{uuid.uuid4()}"
        db_session.add(
            FilePipelineTiming(
                task_id=task_id,
                file_id=media.id,
                user_id=owner.id,
                created_at=base if same_instant else base + timedelta(seconds=n),
            )
        )
        ids.append(task_id)
    db_session.commit()
    return ids


def _walk(
    client, headers, path: str, owner_uuid, limit: int, max_pages: int = 20
) -> list[list[str]]:
    pages, cursor = [], None
    while True:
        params = {"limit": limit, "user_uuid": str(owner_uuid)}
        if cursor:
            params["cursor"] = cursor
        response = client.get(path, params=params, headers=headers)
        assert response.status_code == status.HTTP_200_OK, response.text
        body = response.json()
        pages.append([i["task_id"] for i in body["items"]])
        cursor = body["next_cursor"]
        if cursor is None or len(pages) > max_pages:
            return pages


@pytest.mark.parametrize("same_instant", [False, True])
def test_timing_list_pages_without_repeating_or_skipping(
    client, admin_token_headers, admin_user, db_session, same_instant
):
    created = _rows(db_session, admin_user, 5, same_instant=same_instant)
    pages = _walk(client, admin_token_headers, "/api/admin/timing", admin_user.uuid, 2)
    assert [len(p) for p in pages] == [2, 2, 1]
    flat = [t for p in pages for t in p]
    assert len(flat) == len(set(flat)) == 5
    assert set(flat) == set(created)


def test_timing_summary_pages_without_repeating_or_skipping(
    client, admin_token_headers, admin_user, db_session
):
    # The summary lists every user's rows (it has no owner filter), so on a deployment it also
    # pages over the timings the library's own uploads left (run 4, D-028). Count them first.
    existing = db_session.execute(text("SELECT count(*) FROM file_pipeline_timing")).scalar_one()
    created = _rows(db_session, admin_user, 5)
    total = existing + len(created)
    pages = _walk(
        client,
        admin_token_headers,
        "/api/admin/timing-summary/recent",
        admin_user.uuid,
        2,
        max_pages=total,
    )
    assert [len(p) for p in pages] == [2] * (total // 2) + [1] * (total % 2)
    flat = [t for p in pages for t in p]
    assert len(flat) == len(set(flat)) == total
    assert set(created) <= set(flat)


@pytest.mark.parametrize("path", ["/api/admin/timing", "/api/admin/timing-summary/recent"])
@pytest.mark.parametrize(
    "raw",
    ["not-a-cursor", [1, 2], ["x"], [1, 2, 3]],
    ids=["garbage", "two-ints", "one-string", "three-ints"],
)
def test_a_foreign_cursor_is_422_invalid_cursor(client, admin_token_headers, path, raw):
    token = raw if isinstance(raw, str) else encode_cursor(raw)
    response = client.get(f"{path}?cursor={token}", headers=admin_token_headers)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert response.json()["detail"] == {"code": "invalid_cursor"}


@pytest.mark.parametrize("path", ["/api/admin/timing", "/api/admin/timing-summary/recent"])
def test_an_oversized_cursor_or_limit_is_422(client, admin_token_headers, path):
    long_cursor = client.get(f"{path}?cursor={'a' * 513}", headers=admin_token_headers)
    assert long_cursor.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    too_many = client.get(f"{path}?limit=101", headers=admin_token_headers)
    assert too_many.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_timing_detail_is_its_model(client, admin_token_headers, admin_user, db_session):
    task_id = _rows(db_session, admin_user, 1)[0]
    with patch("app.utils.benchmark_timing.fetch_all_strict", return_value={}):
        response = client.get(f"/api/admin/timing/{task_id}", headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    assert TimingDetail.model_validate(response.json()).source == ["postgres"]


def test_timing_list_is_its_model(client, admin_token_headers):
    response = client.get("/api/admin/timing", headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    assert TimingPage.model_validate(response.json()).count >= 0


class _RegistryDown:
    def find_model_by_name(self, _name):
        raise ServiceUnavailableError("The ML model registry is unavailable.")


@pytest.mark.parametrize("verb", ["deploy", "undeploy"])
def test_an_unreadable_registry_is_503(client, admin_token_headers, verb):
    with patch(
        "app.services.search.ml_model_service.get_ml_model_service",
        return_value=_RegistryDown(),
    ):
        response = client.post(f"{_NEURAL}/{verb}", headers=admin_token_headers)
    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


@pytest.mark.parametrize("verb", ["register", "deploy", "undeploy"])
def test_a_model_outside_the_registry_is_400(client, admin_token_headers, verb):
    response = client.post(
        f"/api/search/models/neural/not-in-the-registry/{verb}", headers=admin_token_headers
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_timing_list_rejects_a_foreign_cursor(client, admin_token_headers):
    response = client.get("/api/admin/timing?cursor=not-a-cursor", headers=admin_token_headers)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert response.json()["detail"] == {"code": "invalid_cursor"}


def test_timing_list_limit_is_bounded(client, admin_token_headers):
    response = client.get("/api/admin/timing?limit=101", headers=admin_token_headers)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
