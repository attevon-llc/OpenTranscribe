"""The ASR response models describe what the routes send: validating the payload drops nothing.

``response_model`` strips every key the model does not declare. The frontend reads
``downloaded`` and ``allowed_for_users`` and defaults a missing ``downloaded`` to true, so a
schema that lagged the payload would show every local model as downloaded without an error.
"""

from __future__ import annotations

from types import SimpleNamespace

from app.api.endpoints.asr.asr_config_state import _config_to_dict
from app.schemas.asr_settings import ASRProviderCatalog
from app.schemas.asr_settings import ASRStatusResponse
from app.schemas.asr_settings import UserASRSettingsResponse
from app.services.asr.asr_provider_policy import ProviderPolicy
from app.services.asr.asr_provider_policy import visible_providers
from app.services.asr.catalog import ASR_PROVIDER_CATALOG


def _dropped(payload: dict, model_dump: dict) -> list[str]:
    return sorted(set(payload) - set(model_dump))


def test_the_provider_catalog_keeps_every_key_a_provider_and_model_carries() -> None:
    providers = visible_providers(
        list(ASR_PROVIDER_CATALOG.values()), "admin", ProviderPolicy(allowed=None, own_keys=True)
    )
    for provider in providers:
        for model in provider["models"]:
            if provider["id"] == "local":
                model["downloaded"] = True
    shown = ASRProviderCatalog.model_validate({"providers": providers}).model_dump(
        exclude_unset=True
    )["providers"]
    dropped: dict[str, list[str]] = {}
    for sent, kept in zip(providers, shown, strict=True):
        dropped[sent["id"]] = _dropped({k: v for k, v in sent.items() if k != "models"}, kept)
        for sent_model, kept_model in zip(sent["models"], kept["models"], strict=True):
            dropped[f"{sent['id']}/{sent_model['id']}"] = _dropped(sent_model, kept_model)
    assert providers, "the catalog is empty"
    assert {name: keys for name, keys in dropped.items() if keys} == {}


def test_a_serialised_config_keeps_every_key() -> None:
    config = SimpleNamespace(
        id=1,
        uuid="6f1b8f3e-0c1d-4c52-9a43-3a1d2f8a9b10",
        name="mine",
        provider="openai",
        model_name="whisper-1",
        base_url=None,
        region=None,
        is_active=True,
        api_key="secret",
        access_key_id=None,
        last_tested=None,
        test_status=None,
        test_message=None,
        is_shared=False,
        shared_at=None,
        created_at=None,
        updated_at=None,
    )
    sent = _config_to_dict(config)
    assert not _dropped(sent, UserASRSettingsResponse.model_validate(sent).model_dump())


def test_the_status_payload_keeps_its_engine_and_capability_fields() -> None:
    assert {"engine_backend_active", "active_model_capabilities"} <= set(
        ASRStatusResponse.model_fields
    )
