"""Neural-search bootstrap adopts an ML Commons model; it never downloads or registers one (FD-7).

v0.8.0 makes the engine's ``/v1/embeddings`` the default search embedder
(``SEARCH_EMBEDDING_PROVIDER=remote``). Its parity switch compares the engine with the ML Commons
model an UPGRADED install already has registered and deployed, and keeps that model as the
query-time fallback. So the explicit ``SEARCH_EMBEDDING_PROVIDER=opensearch`` opt-in and the
upgrade fallback stay, but only as "adopt the model the cluster already has".

A fresh install has no ML Commons model. Before this change the bootstrap then fetched a
libtorch artifact from artifacts.opensearch.org, registered it over ``file://`` and deployed it,
for an embedder nothing used. Now it reports ``degraded`` with a fixed sentence and touches
nothing.

Docs read for the settings involved:
https://docs.opensearch.org/latest/ml-commons-plugin/cluster-settings/ (deployed models
auto-redeploy after a cluster failure by default).
"""

from __future__ import annotations

import importlib.util
from typing import Any
from unittest.mock import patch

import pytest

from app.core.config import settings
from app.services.search import neural_bootstrap as nb
from app.services.search.ml_model_deployment import MLModelDeploymentMixin
from app.services.search.ml_model_registration import MLModelRegistrationMixin

#: Anything that would put a model on a cluster that has none.
_MUTATIONS = (
    "register_model",
    "register_model_from_url",
    "register_model_from_local",
    "ensure_model_deployed",
    "deploy_model",
)


class _Cluster:
    """The ML service surface the bootstrap touches, over a cluster with a given model state."""

    def __init__(self, *, active_id: str | None, state: str | None) -> None:
        self.active_id = active_id
        self.state = state
        self.calls: list[str] = []

    def get_active_model_id(self) -> str | None:
        return self.active_id

    def get_model_status(self, model_id: str, **_kw: Any) -> dict[str, Any]:
        if self.state is None:
            return {}
        return {"model_id": model_id, "state": self.state, "deployed": self.state == "DEPLOYED"}

    def configure_ml_settings(self) -> bool:
        self.calls.append("configure_ml_settings")
        return True

    def _deploy_registered(self, _name: str, model_id: str) -> str | None:
        self.calls.append("_deploy_registered")
        self.state = "DEPLOYED"
        return model_id

    def set_active_model_id(self, model_id: str) -> None:
        self.calls.append(f"set_active_model_id:{model_id}")
        self.active_id = model_id

    def __getattr__(self, name: str) -> Any:
        if name in _MUTATIONS:

            def _forbidden(*_a: Any, **_k: Any) -> None:
                raise AssertionError(f"the bootstrap must not call {name}")

            return _forbidden
        raise AttributeError(name)


@pytest.fixture(autouse=True)
def _opted_in_to_the_ml_commons_embedder(monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_EMBEDDING_PROVIDER", "opensearch")
    monkeypatch.setattr(settings, "OPENSEARCH_EMBEDDING_MODE", "local")
    monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_MODEL_ID", "")
    monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", True)


def _bootstrap(
    cluster: _Cluster, *, pipeline_ok: bool = True
) -> tuple[nb.BootstrapResult, list[Any]]:
    """Run the bootstrap; return its result and the ``ensure_neural_ingest_pipeline`` calls."""
    with (
        patch.object(nb, "neural_search_ready", return_value=False),
        patch("app.services.search.ml_model_service.get_ml_model_service", return_value=cluster),
        patch(
            "app.services.search.pipelines.ensure_neural_ingest_pipeline",
            return_value=pipeline_ok,
        ) as pipeline,
        patch("urllib.request.urlopen", side_effect=AssertionError("no network")) as urlopen,
        patch("urllib.request.urlretrieve", side_effect=AssertionError("no network")) as retrieve,
    ):
        result = nb.ensure_neural_search_bootstrap()
    urlopen.assert_not_called()
    retrieve.assert_not_called()
    return result, list(pipeline.call_args_list)


def test_a_fresh_install_with_the_opt_in_is_degraded_and_registers_nothing():
    """The red-first test: no model on the cluster, no register, no download, a fixed sentence."""
    cluster = _Cluster(active_id=None, state=None)

    result, pipeline_calls = _bootstrap(cluster)

    assert (result.state, result.stage) == ("degraded", "register_deploy")
    assert result.detail == nb.NO_REGISTERED_MODEL_DETAIL
    assert "SEARCH_EMBEDDING_PROVIDER=remote" in result.detail
    assert "managed" in result.detail
    assert cluster.calls == [], "a cluster with no model must be left untouched"
    assert pipeline_calls == []


def test_the_same_holds_in_managed_mode(monkeypatch):
    monkeypatch.setattr(settings, "OPENSEARCH_EMBEDDING_MODE", "managed")
    cluster = _Cluster(active_id=None, state=None)

    result, _ = _bootstrap(cluster)

    assert (result.state, result.detail) == ("degraded", nb.NO_REGISTERED_MODEL_DETAIL)
    assert cluster.calls == []


def test_a_deployed_model_is_adopted_and_the_pipeline_wired_to_it():
    cluster = _Cluster(active_id="model-1", state="DEPLOYED")

    result, pipeline_calls = _bootstrap(cluster)

    assert (result.state, result.model_id) == ("ok", "model-1")
    assert "_deploy_registered" not in cluster.calls
    assert [c.args for c in pipeline_calls] == [("model-1",)]


def test_a_registered_but_undeployed_model_is_deployed_not_reregistered():
    """The upgrade case: the model exists but the node restarted (control for the red test)."""
    cluster = _Cluster(active_id=None, state="REGISTERED")
    settings.OPENSEARCH_NEURAL_MODEL_ID = "model-2"

    result, _ = _bootstrap(cluster)

    assert (result.state, result.model_id) == ("ok", "model-2")
    assert cluster.calls[:2] == ["configure_ml_settings", "_deploy_registered"]


def test_a_deploy_that_fails_is_degraded_with_the_model_id(monkeypatch):
    cluster = _Cluster(active_id="model-3", state="REGISTERED")
    monkeypatch.setattr(cluster, "_deploy_registered", lambda *_a: None)

    result, pipeline_calls = _bootstrap(cluster)

    assert (result.state, result.stage, result.model_id) == (
        "degraded",
        "register_deploy",
        "model-3",
    )
    assert pipeline_calls == []


def test_no_download_or_file_registration_code_is_left():
    assert importlib.util.find_spec("app.services.search.model_downloader") is None
    for name in (
        "get_local_model_path",
        "can_register_offline",
        "get_available_local_models",
        "register_model_from_local",
        "register_model_from_url",
        "ensure_model_deployed",
    ):
        assert not hasattr(MLModelRegistrationMixin, name), name
        assert not hasattr(MLModelDeploymentMixin, name), name
    assert not hasattr(nb, "_bootstrap_local_mode")


def test_the_admin_register_endpoint_still_has_its_registry_call():
    """The one explicit operator action against OpenSearch's own registry stays."""
    assert hasattr(MLModelRegistrationMixin, "register_model")
