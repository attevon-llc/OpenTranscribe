"""``openai_compatible`` wiring (#883): schema, catalog, factory, policy."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.exceptions import ASRConfigurationError
from app.schemas.asr_settings import ASRConnectionTestRequest
from app.schemas.asr_settings import UserASRSettingsCreate
from app.services.asr.asr_provider_policy import cloud_provider_ids
from app.services.asr.catalog import ASR_PROVIDER_CATALOG
from app.services.asr.factory import ASRProviderFactory
from app.services.asr.openai_compatible_provider import OpenAICompatibleProvider
from tests.fixtures.helpers import stub_public_dns


def _create(**over):
    return UserASRSettingsCreate(name="mine", provider="openai_compatible", model_name="m", **over)


@pytest.mark.parametrize("url", [None, "", "   "])
def test_create_without_base_url_is_422(url):
    with pytest.raises(ValidationError, match="base_url"):
        _create(base_url=url)


def test_create_rejects_credentials_in_the_url():
    with pytest.raises(ValidationError, match="credentials"):
        _create(base_url="http://u:p@asr.example.com")


def test_create_with_base_url_is_ok_and_key_is_optional():
    cfg = _create(base_url="https://asr.example.com/v1")
    assert cfg.api_key is None


def test_connection_test_request_requires_base_url():
    with pytest.raises(ValidationError, match="base_url is required"):
        ASRConnectionTestRequest(provider="openai_compatible", model_name="m")


def test_other_providers_still_do_not_need_a_base_url():
    assert UserASRSettingsCreate(name="x", provider="openai", model_name="whisper-1")


def test_catalog_entry_contract():
    entry = ASR_PROVIDER_CATALOG["openai_compatible"]
    assert entry["supports_custom_url"] is True
    assert entry["requires_api_key"] is False
    assert entry["supports_diarization"] is False
    assert [m["id"] for m in entry["models"]] == ["custom"]
    assert "openai_compatible" in cloud_provider_ids()


def test_factory_builds_the_provider_and_forwards_base_url(monkeypatch):
    stub_public_dns(monkeypatch, domain="asr.example.com")
    provider = ASRProviderFactory.create_from_config(
        "openai_compatible", None, "my-model", base_url="https://asr.example.com"
    )
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider._base_url == "https://asr.example.com/v1"
    assert provider._model_name == "my-model"


def test_factory_refuses_a_private_url_through_the_test_connection_path(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "ASR_ALLOW_PRIVATE_ENDPOINTS", False, raising=False)
    with pytest.raises(ASRConfigurationError, match="ASR_ALLOW_PRIVATE_ENDPOINTS"):
        ASRProviderFactory.create_from_config(
            "openai_compatible", None, "m", base_url="http://10.0.0.5:8000"
        )


def test_not_selectable_from_env():
    assert (
        "openai_compatible"
        not in __import__("app.services.asr.factory", fromlist=["_ENV_MODEL"])._ENV_MODEL
    )
