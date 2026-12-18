"""Two models of one name: ``find_model_by_name`` must pick the one that works.

A registration that outlived its wait used to be followed by a second registration of the same
model, leaving two models of one name -- one DEPLOYED, one not. Bootstrap no longer registers
(v0.8.0, FD-7), but an upgraded cluster can still hold such a pair, and the admin endpoints
resolve a name through ``find_model_by_name``, which returned whichever the search listed first.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

NAME = "huggingface/sentence-transformers/all-MiniLM-L6-v2"


def _model(model_id: str, state: str) -> dict[str, Any]:
    return {
        "model_id": model_id,
        "name": NAME,
        "state": state,
        "deployed": state == "DEPLOYED",
    }


@pytest.fixture
def service(monkeypatch):
    from app.services.search import ml_model_service

    svc = ml_model_service.OpenSearchMLModelService.__new__(
        ml_model_service.OpenSearchMLModelService
    )
    svc._client = MagicMock()
    monkeypatch.setattr(svc, "_ensure_client", lambda: True)
    return svc


def test_the_deployed_model_wins_over_an_undeployed_duplicate(service, monkeypatch):
    monkeypatch.setattr(
        service,
        "list_models",
        lambda deployed_only=False, raise_on_error=False: [
            _model("dup-undeployed", "REGISTERED"),
            _model("ok", "DEPLOYED"),
        ],
    )

    assert service.find_model_by_name(NAME) == "ok"


def test_an_in_flight_model_beats_a_failed_one_and_ties_keep_search_order(service, monkeypatch):
    monkeypatch.setattr(
        service,
        "list_models",
        lambda deployed_only=False, raise_on_error=False: [
            _model("failed", "REGISTER_FAILED"),
            _model("busy", "REGISTERING"),
            _model("busy2", "DEPLOYING"),
        ],
    )

    assert service.find_model_by_name(NAME) == "busy"
    assert service.find_model_by_name("nothing-by-this-name") is None
