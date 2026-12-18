"""Shared helpers for the LLM configuration endpoints (credentials, visibility, activation)."""

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app import models
from app import schemas
from app.core.llm_providers import requires_admin
from app.core.llm_providers import uses_adc_credentials
from app.core.llm_providers import uses_aws_credentials
from app.core.llm_providers import validate_options
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_llm_config_by_uuid
from app.services.accounts.user_setting_queries import delete_settings_holding_value
from app.services.accounts.user_setting_queries import find_user_setting
from app.services.accounts.user_setting_queries import upsert_user_setting
from app.services.llm.bedrock_settings import BedrockConnection
from app.services.llm.bedrock_settings import connection_from_encrypted
from app.services.llm.bedrock_settings import merge_stored
from app.services.llm.bedrock_settings import pack_stored
from app.services.llm.bedrock_settings import public_view_of_row
from app.services.llm.llm_config_queries import deactivate_other_llm_configs
from app.services.llm.llm_config_queries import find_own_llm_config
from app.services.llm.llm_config_queries import llm_config_is_visible
from app.services.llm.llm_connection_view import ConnectionView
from app.services.llm.llm_connection_view import build_views
from app.utils.encryption import SecretDecryptionError
from app.utils.encryption import encrypt_api_key
from app.utils.encryption import test_encryption

_AWS_FIELDS = (
    "aws_region",
    "aws_access_key_id",
    "aws_secret_access_key",
    "aws_session_token",
)


ADMIN_ONLY_PROVIDER_CODE = "llm_provider_admin_only"
ADMIN_ONLY_PROVIDER_MESSAGE = "This provider can only be configured or tested by an administrator."


def assert_provider_allowed(user: models.User, *providers: object) -> None:
    """Refuse a non-admin any provider whose spec says ``requires_admin`` (403, fixed body).

    The body never names a project or says whether one exists. Using a connection an admin
    shared is not gated: only configuring and testing are.
    """
    if not user.is_admin and any(requires_admin(p) for p in providers):
        raise HTTPException(
            status_code=403,
            detail={"code": ADMIN_ONLY_PROVIDER_CODE, "message": ADMIN_ONLY_PROVIDER_MESSAGE},
        )


CONNECTION_DISABLED_CODE = "llm_connection_disabled"
CONNECTION_DISABLED_MESSAGE = "A disabled connection cannot be the default. Enable it first."
DEFAULT_CANNOT_BE_DISABLED_CODE = "llm_default_connection_cannot_be_disabled"
DEFAULT_CANNOT_BE_DISABLED_MESSAGE = (
    "This is your default connection. Make another connection the default before disabling it."
)


def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, "message": message})


def assert_can_be_default(*, enabled: bool) -> None:
    """Refuse (409, fixed body) to make a connection that is (or becomes) disabled the default.

    Enabling it as a side effect was rejected: a click on "Set as default" must not switch a
    connection back on that the user had paused, because it would then receive transcripts.
    """
    if not enabled:
        raise _conflict(CONNECTION_DISABLED_CODE, CONNECTION_DISABLED_MESSAGE)


def assert_default_not_disabled(db: Session, user_id: int, config: models.UserLLMSettings) -> None:
    """Refuse (409, fixed body) to disable the connection that is the user's default.

    With the default off nothing would answer an untasked call, and falling back to the
    deployment's provider would be an unasked move of the user's transcripts. The user makes
    another connection the default first.
    """
    default = find_user_setting(db, user_id, "active_llm_config_id")
    if default is not None and default.setting_value == str(config.id):
        raise _conflict(DEFAULT_CANNOT_BE_DISABLED_CODE, DEFAULT_CANNOT_BE_DISABLED_MESSAGE)


def _encrypt_bedrock_fields(
    settings_in: schemas.UserLLMSettingsCreate | schemas.UserLLMSettingsUpdate,
    existing: str | None,
) -> str | None:
    """The encrypted Bedrock blob after applying the request's aws_* fields to ``existing``.

    Blank credential fields keep what is stored; ``clear_aws_credentials`` drops the stored
    key pair so the configuration falls back to the server's credential chain. Nothing here
    is ever logged or returned.
    """
    fields_set = settings_in.model_fields_set
    replaces_credentials = bool(
        settings_in.aws_access_key_id and settings_in.aws_secret_access_key
    ) or bool(getattr(settings_in, "clear_aws_credentials", False))
    try:
        current = connection_from_encrypted(existing)
    except SecretDecryptionError:
        # An unreadable blob is only fatal when the request keeps part of it. A request that
        # supplies a whole new key pair (or clears the pair) replaces it, which is how the
        # user recovers; anything else answers 409 stored_value_unreadable (main.py).
        if not replaces_credentials:
            raise
        current = BedrockConnection()
    merged = merge_stored(
        current,
        region=settings_in.aws_region,
        region_given="aws_region" in fields_set,
        access_key_id=settings_in.aws_access_key_id,
        secret_access_key=settings_in.aws_secret_access_key,
        session_token=settings_in.aws_session_token,
        clear_credentials=bool(getattr(settings_in, "clear_aws_credentials", False)),
    )
    if existing and merged == current:
        return existing  # nothing changed: keep the stored ciphertext as it is
    plaintext = pack_stored(merged)
    if plaintext is None:
        return None
    if not test_encryption():
        raise HTTPException(status_code=500, detail="Encryption system is not working properly")
    encrypted = encrypt_api_key(plaintext)
    if not encrypted:
        raise HTTPException(status_code=500, detail="Failed to encrypt AWS credentials")
    return encrypted


def _view_fields(view: ConnectionView) -> dict[str, Any]:
    """The derived card fields (egress, health, tasks, 30-day usage) as ``UserLLMSettingsPublic`` input."""
    return {
        "egress": view.egress,
        "health": {
            "state": view.health.state,
            "last_used_at": view.health.last_used_at,
            "last_error_at": view.health.last_error_at,
            "last_error_code": view.health.last_error_code,
        },
        "tasks": list(view.tasks),
        "usage_30d": {
            "tokens": view.tokens_30d,
            "estimated_cost_usd": view.estimated_cost_usd_30d,
        },
    }


def _public_views(
    db: Session,
    viewer_id: int,
    configs: list[models.UserLLMSettings],
    views: dict[int, ConnectionView] | None = None,
) -> list[schemas.UserLLMSettingsPublic]:
    """Public schemas for ``configs`` with their derived fields, in two queries for the lot.

    Pass ``views`` (from :func:`build_views`) when the page already built them for a larger set.
    """
    views = views if views is not None else build_views(db, viewer_id, configs)
    publics = [schemas.UserLLMSettingsPublic.model_validate(c) for c in configs]
    for config, public in zip(configs, publics, strict=True):
        fields = _view_fields(views[config.id])
        public.aws_region, public.has_aws_credentials = public_view_of_row(
            config.provider, config.api_key
        )
        public.egress = fields["egress"]
        public.health = schemas.ConnectionHealthPublic.model_validate(fields["health"])
        public.tasks = fields["tasks"]
        public.usage_30d = schemas.ConnectionUsage30d.model_validate(fields["usage_30d"])
    return publics


def _public_view(
    db: Session, viewer_id: int, config: models.UserLLMSettings
) -> schemas.UserLLMSettingsPublic:
    """One configuration as the caller sees it, with its derived fields."""
    return _public_views(db, viewer_id, [config])[0]


def _enrich_with_owner(
    config: models.UserLLMSettings,
    owner: models.User | None,
    is_own: bool,
    view: ConnectionView | None = None,
) -> dict:
    """Build a UserLLMSettingsPublic-compatible dict with owner attribution."""
    aws_region, has_aws_credentials = public_view_of_row(config.provider, config.api_key)
    return {
        **(_view_fields(view) if view is not None else {}),
        "uuid": config.uuid,
        "user_id": owner.uuid if owner else config.user_id,
        "name": config.name,
        "provider": config.provider,
        "model_name": config.model_name,
        "base_url": config.base_url,
        "max_tokens": config.max_tokens,
        "temperature": config.temperature,
        "is_active": config.is_active,
        "is_enabled": config.is_enabled,
        "last_tested": config.last_tested,
        "test_status": config.test_status,
        "test_message": config.test_message,
        "has_api_key": config.has_api_key,
        "aws_region": aws_region,
        "has_aws_credentials": has_aws_credentials,
        "provider_options": config.provider_options,
        "is_shared": config.is_shared,
        "shared_at": config.shared_at,
        "owner_name": owner.full_name if owner else None,
        "owner_role": owner.role if owner else None,
        "is_own": is_own,
        "created_at": config.created_at,
        "updated_at": config.updated_at,
    }


def _get_accessible_config(db: Session, config_uuid: UUID | str, ctx: RequestContext) -> Any:
    """Load a config the caller owns or that is shared within the caller's tenant.

    Another tenant's shared config answers exactly like another user's private one.
    """
    user_config = get_llm_config_by_uuid(db, config_uuid)
    if user_config.user_id != ctx.user.id and not llm_config_is_visible(
        db, user_config.id, ctx.user.id, ctx.org_id
    ):
        raise HTTPException(status_code=403, detail="Not authorized to access this configuration")
    return user_config


def _clear_shared_active_references(
    db: Session, config_id: int, setting_key: str, *, exclude_user_id: int | None = None
) -> None:
    """Remove UserSetting rows pointing to a deleted/unshared config (for non-owners)."""
    delete_settings_holding_value(db, setting_key, str(config_id), exclude_user_id=exclude_user_id)


def _set_active_configuration(db: Session, user_id: int, config_id: int) -> None:
    """Set the active LLM configuration for a user, exclusively.

    ``UserSetting.active_llm_config_id`` is the source of truth (per
    ``UserLLMSettings``'s own docstring), but ``UserLLMSettings.is_active`` is a real,
    queryable column also exposed on the wire (``UserLLMSettingsPublic.is_active``) — so
    this is the ONE place that keeps it in sync. Before issue #607, `is_active` defaulted
    `True` on every row and was never flipped when a different config became active, so
    `GET /api/llm-settings` could report multiple configurations simultaneously as
    `is_active: true` while only one was tracked as real. Every caller that changes the
    active config (creation's first-config auto-activate, this endpoint's own
    `/set-active`, and delete's auto-promote-remaining) funnels through this one function,
    so fixing it here closes every entry point at once.

    Both the bulk deactivate and the target-activate below are scoped to
    ``UserLLMSettings.user_id == user_id`` -- the CALLING user's own rows, never the
    config's actual owner. ``UserSetting.active_llm_config_id`` (the real selector) is
    updated for `user_id` regardless of who owns `config_id`, so activating a config
    someone else shared with you still correctly selects it for your own use -- but the
    owner-scoped queries here find no matching row for it, so their `is_active` column is
    never touched. This is deliberate, not a gap: `is_active` is a per-owner display flag
    ("is this MY config"), and flipping another user's row would misreport which of
    *their* own configs is active in their own UI. Treat `active_llm_config_id` as the
    authority for "what am I using" and `is_active` as "what does the owner see
    highlighted" -- the two questions have different answers for a shared config in use
    by a non-owner (issue #620 item 8d).
    """
    upsert_user_setting(db, user_id, "active_llm_config_id", config_id)

    # Exclusive toggle: every OTHER config of this user's own is deactivated in the same
    # transaction. `synchronize_session=False` matches this file's existing bulk-update
    # convention (`_clear_shared_active_references`) — cheap here since a user's LLM
    # config count is always small, and `config_id` is excluded so it can never stomp the
    # explicit activation below.
    deactivate_other_llm_configs(db, user_id, config_id)

    # Set the target row True via the ORM (not the bulk statement above) so an
    # already-loaded instance in THIS session — e.g. the caller's own `user_config` —
    # picks up the change through SQLAlchemy's identity map, rather than returning a
    # stale `is_active` in the response the caller builds right after this call.
    target = find_own_llm_config(db, user_id, config_id)
    if target is not None and not target.is_active:
        target.is_active = True
        db.add(target)

    db.commit()


def _apply_provider_options(
    settings_in: schemas.UserLLMSettingsUpdate,
    user_config: models.UserLLMSettings,
    update_data: dict[str, Any],
) -> None:
    """Put the validated ``provider_options`` for an update into ``update_data``.

    A request that names options replaces the ones it names (the rest stay while the provider
    is unchanged); a provider change starts from nothing, so options never carry across.
    Validation is the provider's own (``ProviderSpec.options``); a bad value is a 422 whose
    sentence never echoes the value.
    """
    effective_provider = str(update_data.get("provider", user_config.provider))
    provider_changed = effective_provider != str(user_config.provider)
    given = "provider_options" in settings_in.model_fields_set
    if not given and not provider_changed:
        update_data.pop("provider_options", None)
        return
    kept = {} if provider_changed else dict(user_config.provider_options or {})
    try:
        update_data["provider_options"] = validate_options(
            effective_provider, {**kept, **(settings_in.provider_options or {})}
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _apply_credential_update(
    settings_in: schemas.UserLLMSettingsUpdate,
    user_config: models.UserLLMSettings,
    update_data: dict[str, Any],
) -> None:
    """Put the encrypted ``api_key`` column value for an update into ``update_data``.

    Bedrock keeps a credentials blob in the column; every other provider keeps an API key.
    The two never carry across a provider change, and an empty API key removes the stored one.
    """
    effective_provider = str(update_data.get("provider", user_config.provider))
    if effective_provider != str(user_config.provider) and (
        uses_aws_credentials(effective_provider)
        or uses_aws_credentials(user_config.provider)
        or uses_adc_credentials(effective_provider)
        or uses_adc_credentials(user_config.provider)
    ):
        update_data["api_key"] = None

    if uses_adc_credentials(effective_provider):
        # Nothing is stored: the server's own Google credentials sign in.
        if settings_in.api_key:
            raise HTTPException(
                status_code=422,
                detail="This provider signs in with the server's Google Cloud credentials; "
                "do not send an API key.",
            )
        return

    if uses_aws_credentials(effective_provider):
        touched = settings_in.model_fields_set & {*_AWS_FIELDS, "clear_aws_credentials"}
        if touched or "api_key" in update_data:
            update_data["api_key"] = _encrypt_bedrock_fields(
                settings_in,
                existing=None if "api_key" in update_data else user_config.api_key,
            )
        return

    if "api_key" not in settings_in.model_fields_set or settings_in.api_key is None:
        return
    if not settings_in.api_key.strip():  # Empty API key means remove it
        update_data["api_key"] = None
        return
    if not test_encryption():
        raise HTTPException(status_code=500, detail="Encryption system is not working properly")
    encrypted_api_key = encrypt_api_key(settings_in.api_key)
    if not encrypted_api_key:
        raise HTTPException(status_code=500, detail="Failed to encrypt API key")
    update_data["api_key"] = encrypted_api_key
