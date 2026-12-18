"""The default search embedder is the engine's ``/v1/embeddings`` (RF-R4, owner decision FD-7).

``SEARCH_EMBEDDING_PROVIDER`` defaults to ``remote``. With no ``SEARCH_EMBEDDING_REMOTE_URLS`` the
endpoint is the engine's HTTP listener (``OT_ENGINE_URL``) and the bearer token is the engine's
internal secret, read from its file, never an environment variable. An operator's own server
(text-embeddings-inference, an explicit URL) is untouched, and never receives the engine's secret.
"""

from __future__ import annotations

import pytest

from app.core.settings.settings_search import SearchSettings
from app.engine_client import http_auth
from app.services.embeddings import endpoint
from app.services.embeddings import factory
from app.services.embeddings.remote_adapter import RemoteEmbeddingProvider

pytestmark = pytest.mark.unit

ENGINE = "http://ot-engine:8710"


@pytest.fixture
def secret_file(tmp_path, monkeypatch):
    path = tmp_path / "ot_engine_internal_secret"
    path.write_text("s3cret-from-file\n", encoding="utf-8")
    monkeypatch.setenv(http_auth.AUTH_FILE_ENV, str(path))
    http_auth._read.cache_clear()
    yield path
    http_auth._read.cache_clear()


@pytest.fixture
def configured(monkeypatch):
    """Settings the endpoint reads, set one by one; ``OT_ENGINE_URL`` points at the engine."""
    monkeypatch.setenv("OT_ENGINE_URL", ENGINE + "/")

    def set_(urls: str = "", key: str = "") -> None:
        monkeypatch.setattr(endpoint.settings, "SEARCH_EMBEDDING_REMOTE_URLS", urls)
        monkeypatch.setattr(endpoint.settings, "SEARCH_EMBEDDING_REMOTE_API_KEY", key)

    return set_


def test_a_new_install_embeds_through_the_remote_provider_by_default() -> None:
    assert SearchSettings().SEARCH_EMBEDDING_PROVIDER == "remote"


def test_with_no_url_the_endpoint_is_the_engine_and_the_key_is_its_secret(
    configured, secret_file
) -> None:
    configured()

    resolved = endpoint.remote_endpoints()

    assert resolved.urls == (ENGINE,)
    assert resolved.api_key == "s3cret-from-file"


def test_an_explicit_engine_url_without_a_key_still_authenticates_with_the_secret(
    configured, secret_file
) -> None:
    configured(urls=ENGINE)
    assert endpoint.remote_endpoints().api_key == "s3cret-from-file"


def test_an_operators_own_server_gets_its_own_key_and_never_the_engine_secret(
    configured, secret_file
) -> None:
    configured(urls="http://tei:80", key="")
    assert endpoint.remote_endpoints() == endpoint.RemoteEndpoints(("http://tei:80",), "")

    configured(urls="http://tei:80", key="tei-key")
    assert endpoint.remote_endpoints().api_key == "tei-key"


def test_an_explicit_key_wins_over_the_engine_secret(configured, secret_file) -> None:
    configured(key="operator-key")
    assert endpoint.remote_endpoints().api_key == "operator-key"


def test_no_secret_file_configured_means_no_key(configured, monkeypatch) -> None:
    monkeypatch.delenv(http_auth.AUTH_FILE_ENV, raising=False)
    configured()
    assert endpoint.remote_endpoints() == endpoint.RemoteEndpoints((ENGINE,), "")


def test_an_unreadable_secret_file_is_a_refusal_not_a_crash(configured, monkeypatch, tmp_path):
    monkeypatch.setenv(http_auth.AUTH_FILE_ENV, str(tmp_path / "missing"))
    http_auth._read.cache_clear()
    configured()
    with pytest.raises(ValueError, match="engine secret") as raised:
        endpoint.remote_endpoints()
    assert str(tmp_path) not in str(raised.value)


def test_the_provider_the_factory_builds_carries_the_engine_url_and_secret(
    configured, secret_file, monkeypatch
) -> None:
    configured()
    monkeypatch.setattr(factory.settings, "SEARCH_EMBEDDING_ALLOW_REMOTE_EGRESS", False)
    spec = factory.spec_for("huggingface/sentence-transformers/all-MiniLM-L6-v2", "remote")

    provider = factory.build_provider("remote", spec)

    assert isinstance(provider, RemoteEmbeddingProvider)
    assert provider._urls == [ENGINE]
    assert provider._headers == {"Authorization": "Bearer s3cret-from-file"}
