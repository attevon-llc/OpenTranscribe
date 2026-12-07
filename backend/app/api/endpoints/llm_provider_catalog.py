"""Supported LLM provider catalog, generated from the provider registry."""

from typing import Any

from fastapi import APIRouter

from app import schemas
from app.core.llm_providers import PROVIDERS

router = APIRouter()


def _get_provider_defaults() -> list[schemas.ProviderDefaults]:
    """Default configuration for every provider the registry offers in the catalog.

    One entry per :class:`~app.core.llm_providers.ProviderSpec` with a ``catalog`` record, in
    registry order; behaviour flags (key required, custom URL, credential kind, discovery)
    come from the spec itself, so the UI and the transport cannot disagree about them.
    """
    return [
        schemas.ProviderDefaults(
            provider=entry.provider,
            default_model=entry.catalog.default_model,
            default_base_url=entry.catalog.default_base_url,
            requires_api_key=entry.requires_api_key,
            supports_custom_url=entry.supports_custom_url,
            max_context_length=entry.catalog.max_context_length,
            description=entry.catalog.description,
            suggested_regions=list(entry.catalog.suggested_regions),
            suggested_models=list(entry.catalog.suggested_models),
            credential_kind=entry.credential,
            requires_admin=entry.requires_admin,
            discovery=entry.discovery,
            base_url_hint=entry.catalog.base_url_hint,
            note_keys=list(entry.catalog.note_keys),
            rejected_params=sorted(entry.rejected_params),
            options=[
                schemas.ProviderOption(
                    name=o.name,
                    label_key=o.label_key,
                    help_key=o.help_key,
                    required=o.required,
                    default=o.default,
                    suggested=list(o.suggested),
                )
                for o in entry.options
            ],
        )
        for entry in PROVIDERS.values()
        if entry.catalog is not None
    ]


@router.get("/providers", response_model=schemas.SupportedProvidersResponse)
def get_supported_providers() -> Any:
    """Get list of supported LLM providers with their default configurations.

    This is the canonical provider catalog (the former ``GET /api/llm/providers``
    handler was dead — it called a nonexistent ``LLMService`` method and always
    500'd — and has been removed).

    Deliberate posture: this route declares NO ``current_user`` dependency, so it
    is served WITHOUT authentication. The payload is non-sensitive static metadata
    (provider names, default models, capability flags) with no per-user or secret
    data, so an open catalog is intentional. Pinned by
    ``test_providers_no_auth_dependency`` so the auth posture can't change silently.
    """
    providers = _get_provider_defaults()
    return schemas.SupportedProvidersResponse(providers=providers)
