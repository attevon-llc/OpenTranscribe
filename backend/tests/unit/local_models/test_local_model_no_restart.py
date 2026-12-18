"""The engine loads models per job, so a local-model switch has no worker restart (v0.8.0)."""

from unittest.mock import MagicMock
from unittest.mock import patch

from fastapi.routing import APIRoute

from app.api.endpoints.local_models import asr_local_model


def test_local_model_routes_are_active_set_and_the_notice_only() -> None:
    """A restart route would promise a worker restart that nothing performs any more."""
    routes = asr_local_model.router.routes
    paths = {route.path for route in routes if isinstance(route, APIRoute)}

    assert len(paths) == len(routes)

    assert paths == {
        "/local-model/active",
        "/local-model/set",
        "/local-model/replacement-notice/dismiss",
    }


def test_active_local_model_reports_no_worker_state() -> None:
    """``loaded_models`` was the per-worker report a restart was confirmed against."""
    with (
        patch.object(asr_local_model, "find_system_setting", return_value=None),
        patch("app.services.asr.model_discovery.served_local_models", return_value=[]),
    ):
        body = asr_local_model.get_active_local_model(db=MagicMock(), current_user=MagicMock())

    assert "loaded_models" not in body
