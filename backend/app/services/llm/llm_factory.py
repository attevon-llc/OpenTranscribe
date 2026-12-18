"""Construction of :class:`LLMService` from user, system and per-conversation settings.

Split out of ``llm_service`` (v0.7.0 L07) as one concern: every ``create_from_*`` factory,
the user/system configuration resolution and the stored-credential decryption. The mixin
refers to ``LLMService`` and its error types through function-local imports because
``llm_service`` imports this module; going through ``LLMService`` (not this class) also keeps
a patch of any ``LLMService`` attribute effective for these call paths.
"""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.enums import LLMTask
from app.core.llm_providers import LLMCredentialKind
from app.core.llm_providers import effective_base_url
from app.core.llm_providers import env_options
from app.core.llm_providers import spec
from app.core.llm_providers import uses_aws_credentials
from app.services.llm.bedrock_settings import BedrockConnection
from app.services.llm.bedrock_settings import connection_from_encrypted
from app.services.llm.bedrock_settings import resolve_region
from app.services.llm.llm_task_queries import find_assigned_config_id
from app.services.llm.llm_types import LLMConfig
from app.services.llm.llm_types import LLMProvider
from app.utils.encryption import SecretDecryptionError

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.user_llm_settings import UserLLMSettings
    from app.services.llm.llm_service import LLMService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ResolvedUserLLM:
    """A user's active LLM configuration row, validated but not yet built into a client."""

    settings: "UserLLMSettings"
    provider: LLMProvider
    api_key: str | None
    base_url: str | None
    bedrock: BedrockConnection | None = None


@dataclass(frozen=True)
class EffectiveConnection:
    """Which connection serves a task for a user, as far as a DB-only look can tell."""

    #: Public id of the stored connection; ``None`` for the system (environment) provider.
    config_uuid: UUID | None
    provider: str
    model: str
    base_url: str | None


class LLMFactoryMixin:
    """Factories for ``LLMService`` (mixed into it; every method is static)."""

    @staticmethod
    def create_from_settings(
        user_id: int | None = None,
        *,
        raise_on_unusable: bool = False,
        task: LLMTask | None = None,
    ) -> "LLMService | None":
        """
        Create LLMService from user-specific settings only

        Args:
            user_id: If provided, attempts to load user-specific settings
            raise_on_unusable: Raise :class:`LLMConfigurationError` for an active but unusable
                configuration instead of returning ``None``, so a caller that talks to the
                person can say "unusable" rather than "none configured".
            task: The kind of work the service is for. The connection the user assigned to it
                wins over their default (see :meth:`_resolve_user_llm_settings`); ``None`` is
                the default connection and is for callers that report it, not for features.

        Returns:
            LLMService configured with user settings, or None if no user LLM is configured
        """
        from app.services.llm.llm_service import LLMConfigurationError
        from app.services.llm.llm_service import LLMService

        # Try to load user-specific settings
        if user_id:
            try:
                user_service = LLMService.create_from_user_settings(user_id, task=task)
                if user_service:
                    return user_service
            except LLMConfigurationError as e:
                logger.warning(f"Unusable LLM configuration for user {user_id}: {e.reason}")
                if raise_on_unusable:
                    raise
                return None

        # No fallback - users must explicitly configure LLM settings
        logger.info(f"No active LLM configuration found for user {user_id}")
        return None

    @staticmethod
    def create_from_config_id(user_id: int, config_id: int) -> "LLMService":
        """Create LLMService from ONE specific LLM configuration the user may use.

        Used by RAG chat, where a conversation can pin a model different from the
        user's active default. Shares the ownership check and key decryption with
        :meth:`create_from_user_settings` so a per-conversation override can never
        reach a configuration the caller isn't entitled to.

        Args:
            user_id: The caller (owner, or a user of a shared configuration).
            config_id: ``user_llm_settings.id`` to load.

        Returns:
            A configured service.

        Raises:
            LLMConfigurationError: the config is missing, not theirs, or unusable.
        """
        from app.db.base import SessionLocal
        from app.models.user_llm_settings import UserLLMSettings
        from app.services.access.tenant_sharing import shared_usable_by
        from app.services.llm.llm_service import LLMConfigFailure
        from app.services.llm.llm_service import LLMConfigurationError
        from app.services.llm.llm_service import LLMService

        db = SessionLocal()
        try:
            user_settings = (
                db.query(UserLLMSettings)
                .filter(
                    UserLLMSettings.id == config_id,
                    UserLLMSettings.is_enabled.is_(True),
                    shared_usable_by(UserLLMSettings.user_id, UserLLMSettings.is_shared, user_id),
                )
                .first()
            )
            if not user_settings:
                logger.warning(f"LLM config {config_id} not available to user {user_id}")
                raise LLMConfigurationError(LLMConfigFailure.NOT_FOUND)

            try:
                api_key, bedrock = LLMService.credentials_from_row(user_settings)
            except ValueError:
                logger.error(f"Failed to decrypt stored credentials for LLM config {config_id}")
                raise LLMConfigurationError(LLMConfigFailure.CREDENTIALS) from None

            from app.services.llm import llm_context_window

            declared_window = int(user_settings.max_tokens)
            try:
                provider = LLMProvider(user_settings.provider)
            except ValueError:
                raise LLMConfigurationError(LLMConfigFailure.UNKNOWN_PROVIDER) from None
            if uses_aws_credentials(provider) and not resolve_region(bedrock):
                raise LLMConfigurationError(LLMConfigFailure.BEDROCK_REGION)
            row_base_url = effective_base_url(
                provider,
                str(user_settings.base_url) if user_settings.base_url else None,
                user_settings.provider_options,
            )
            config = LLMConfig(
                provider=provider,
                model=str(user_settings.model_name),
                api_key=api_key,
                base_url=row_base_url,
                max_tokens=llm_context_window.effective_window(
                    db,
                    provider=str(user_settings.provider),
                    base_url=row_base_url,
                    model=str(user_settings.model_name),
                    declared=declared_window,
                ),
                temperature=float(user_settings.temperature),
                bedrock=bedrock,
                config_id=int(user_settings.id),
            )
            service = LLMService(config)
            service.budget_user_id = user_id
            return service
        except (ValueError, KeyError, TypeError) as e:
            # A database error is not "unavailable": it propagates as an outage.
            logger.error(f"Could not build LLMService from config {config_id}: {e}")
            raise LLMConfigurationError(LLMConfigFailure.INVALID) from None
        finally:
            db.close()

    @staticmethod
    def _resolve_user_llm_settings(
        db: "Session", user_id: int, task: LLMTask | None = None
    ) -> _ResolvedUserLLM | None:
        """The connection the user's ``task`` uses, or ``None`` when they have none.

        Order: the ENABLED connection assigned to ``task``, else the user's active (default)
        one. An assignment to a disabled connection is skipped (the default answers); a default
        that is disabled counts as unavailable and is refused, like a deleted one, because
        replacing it with the system provider unasked would move the user's transcripts.
        ``None`` means NO connection applies (the system fallback is correct). A connection that
        applies but cannot be used raises :class:`LLMConfigurationError` instead, an assigned one
        included: a task never silently moves to another connection, because that would send the
        user's transcripts to a provider they did not choose for it. Deleting a connection
        removes its assignments (``ON DELETE CASCADE``), so that case is "no assignment".

        DB-only (no network). Shared by :meth:`create_from_user_settings` and
        :meth:`is_configured_for_user` so the two cannot disagree about which row
        counts: a dangling or foreign ``active_llm_config_id``, an unshared assigned
        connection, an undecryptable key or an unknown provider string all raise here in both.
        """
        from app import models
        from app.models.user_llm_settings import UserLLMSettings
        from app.services.access.tenant_sharing import shared_usable_by
        from app.services.llm.llm_service import LLMConfigFailure
        from app.services.llm.llm_service import LLMConfigurationError
        from app.services.llm.llm_service import LLMService

        config_id = find_assigned_config_id(db, user_id, task) if task is not None else None
        if config_id is None:
            active_config_setting = (
                db.query(models.UserSetting)
                .filter(
                    models.UserSetting.user_id == user_id,
                    models.UserSetting.setting_key == "active_llm_config_id",
                )
                .first()
            )
            if not active_config_setting or not active_config_setting.setting_value:
                logger.info(
                    f"No active LLM configuration for user {user_id}, checking system settings"
                )
                return None

            try:
                config_id = int(active_config_setting.setting_value)
            except (TypeError, ValueError):
                logger.error(
                    f"Configuration error for user {user_id}: active_llm_config_id "
                    f"{active_config_setting.setting_value!r} is not an integer"
                )
                raise LLMConfigurationError(LLMConfigFailure.BAD_POINTER) from None

        # The connection may be the user's own or one shared within a tenant both belong to;
        # a stored pointer or assignment is re-validated because it outlives membership changes.
        user_settings = (
            db.query(UserLLMSettings)
            .filter(
                UserLLMSettings.id == config_id,
                UserLLMSettings.is_enabled.is_(True),
                shared_usable_by(UserLLMSettings.user_id, UserLLMSettings.is_shared, user_id),
            )
            .first()
        )
        if not user_settings:
            logger.warning(
                f"LLM config {config_id} not found or disabled for user {user_id}, "
                "refusing system fallback"
            )
            raise LLMConfigurationError(LLMConfigFailure.NOT_FOUND)

        try:
            provider = LLMProvider(user_settings.provider)
        except ValueError as e:
            logger.error(f"Configuration error for user {user_id}: {e}")
            raise LLMConfigurationError(LLMConfigFailure.UNKNOWN_PROVIDER) from None

        try:
            api_key, bedrock = LLMService.credentials_from_row(user_settings)
        except ValueError:
            logger.error(f"Failed to decrypt stored credentials for user {user_id}")
            raise LLMConfigurationError(LLMConfigFailure.CREDENTIALS) from None

        if uses_aws_credentials(provider) and not resolve_region(bedrock):
            logger.warning(
                f"Bedrock configuration for user {user_id} has no region and the server has "
                "none either, refusing system fallback"
            )
            raise LLMConfigurationError(LLMConfigFailure.BEDROCK_REGION)

        # The factory parses these; the DB-only answer must agree with it, or the
        # recovery sweep dispatches tasks that can only skip.
        try:
            float(user_settings.temperature)
            int(user_settings.max_tokens)
        except (TypeError, ValueError):
            logger.error(f"LLM temperature/max_tokens not numeric for user {user_id}")
            raise LLMConfigurationError(LLMConfigFailure.INVALID) from None

        base_url = effective_base_url(
            provider,
            str(user_settings.base_url) if user_settings.base_url else None,
            user_settings.provider_options,
        )
        return _ResolvedUserLLM(user_settings, provider, api_key, base_url, bedrock)

    @staticmethod
    def credentials_from_row(
        user_settings: "UserLLMSettings",
    ) -> tuple[str | None, BedrockConnection | None]:
        """``(api_key, bedrock_connection)`` for a stored configuration row.

        The single decryption point for a row's ``api_key`` column. For ``bedrock`` the column
        holds an encrypted JSON blob of region and AWS credentials, so it is unpacked into a
        :class:`BedrockConnection` and ``api_key`` is ``None``; for every other provider it is
        the key itself. A blob or key that will not decrypt raises ``ValueError``.
        """
        stored = user_settings.api_key
        if uses_aws_credentials(user_settings.provider):
            try:
                connection = (
                    connection_from_encrypted(str(stored)) if stored else BedrockConnection()
                )
            except SecretDecryptionError as exc:
                raise ValueError("stored Bedrock credentials could not be decrypted") from exc
            if stored and not (connection.region or connection.has_credentials):
                raise ValueError("stored Bedrock credentials could not be decrypted")
            return None, connection
        if not stored:
            return None, None
        from app.utils.encryption import decrypt_api_key

        try:
            api_key = decrypt_api_key(str(stored))
        except SecretDecryptionError as exc:
            raise ValueError("stored API key could not be decrypted") from exc
        if not api_key:
            raise ValueError("stored API key could not be decrypted")
        return api_key, None

    @staticmethod
    def is_configured_for_user(db: "Session", user_id: int, task: LLMTask | None = None) -> bool:
        """Would :meth:`create_from_settings` build a service for this user and ``task``?

        The cheap, DB-only form of that question — it reads the same settings and
        applies the same checks (provider set, credentials or endpoint present) but
        opens no connection, builds no client and measures no context window. For
        callers that decide whether to dispatch LLM work at all, such as the
        post-transcription recovery sweep: a looser check there dispatches tasks
        that can only skip.
        """
        from app.services.llm.llm_service import LLMService

        return LLMService.describe_for_user(db, user_id, task=task) is not None

    @staticmethod
    def effective_connection_for_user(
        db: "Session", user_id: int, task: LLMTask | None = None
    ) -> EffectiveConnection | None:
        """The connection this user's ``task`` would use, or ``None`` when none is configured.

        The same DB-only resolution as :meth:`create_from_user_settings` (assigned, else active,
        else the system provider; no network). ``config_uuid`` is ``None`` for the system
        provider, which has no stored row.

        Raises:
            LLMConfigurationError: a connection applies but cannot be used. It never reads as
                "none" and never describes another connection.
        """
        from app.services.llm.llm_service import LLMConfigFailure
        from app.services.llm.llm_service import LLMConfigurationError
        from app.services.llm.llm_service import LLMService

        resolved = LLMService._resolve_user_llm_settings(db, user_id, task)
        if resolved is not None:
            if not LLMService._endpoint_resolves(resolved.provider, resolved.base_url):
                raise LLMConfigurationError(LLMConfigFailure.INVALID)
            return EffectiveConnection(
                config_uuid=resolved.settings.uuid,
                provider=resolved.provider.value,
                model=str(resolved.settings.model_name),
                base_url=resolved.base_url,
            )
        system = LLMService._resolve_system_provider()
        if system is None:
            return None
        provider, model, _api_key, base_url = system
        return EffectiveConnection(None, provider.value, model, base_url)

    @staticmethod
    def describe_for_user(
        db: "Session", user_id: int, task: LLMTask | None = None
    ) -> tuple[str, str, str | None] | None:
        """``(provider, model, base_url)`` of the LLM this user's ``task`` would use.

        ``None`` exactly when :meth:`is_configured_for_user` is False; the same DB-only
        resolution (:meth:`effective_connection_for_user`), no network. A user whose connection
        for the task is unusable gets ``None`` -- never the system provider's description.
        """
        from app.services.llm.llm_service import LLMConfigurationError
        from app.services.llm.llm_service import LLMService

        try:
            effective = LLMService.effective_connection_for_user(db, user_id, task)
        except LLMConfigurationError:
            return None
        if effective is None:
            return None
        return effective.provider, effective.model, effective.base_url

    @staticmethod
    def create_from_user_settings(user_id: int, task: LLMTask | None = None) -> "LLMService | None":
        """Create LLMService from the connection the user's ``task`` uses.

        The connection assigned to ``task``, else the user's active configuration. Neither ->
        the system provider (or ``None``). An active
        configuration that cannot be used raises :class:`LLMConfigurationError`; it never
        falls back to the system provider. Database errors propagate.
        """
        from app.db.base import SessionLocal
        from app.services.llm.llm_service import LLMConfigFailure
        from app.services.llm.llm_service import LLMConfigurationError
        from app.services.llm.llm_service import LLMService

        db = SessionLocal()
        try:
            resolved = LLMService._resolve_user_llm_settings(db, user_id, task)
            if resolved is None:
                system = LLMService.create_from_system_settings()
                if system is not None:
                    system.budget_user_id = user_id
                return system
            user_settings = resolved.settings

            # Create config from user settings - USER'S DECLARED CONTEXT WINDOW, narrowed
            # only by a MEASURED ceiling read off the live server (#833) -- never inferred.
            from app.services.llm import llm_context_window

            temperature_float = float(user_settings.temperature)
            declared_window = int(user_settings.max_tokens)

            config = LLMConfig(
                provider=resolved.provider,
                model=str(user_settings.model_name),
                api_key=resolved.api_key,
                base_url=resolved.base_url,
                bedrock=resolved.bedrock,
                max_tokens=llm_context_window.effective_window(
                    db,
                    provider=str(user_settings.provider),
                    base_url=resolved.base_url,
                    model=str(user_settings.model_name),
                    declared=declared_window,
                ),
                temperature=temperature_float,
                config_id=int(user_settings.id),
            )

            logger.info(
                f"Created LLMService for user {user_id}: {resolved.provider}/{user_settings.model_name}, user_context_window={user_settings.max_tokens}"
            )
            service = LLMService(config)
            service.budget_user_id = user_id
            return service

        except (ValueError, TypeError, KeyError) as e:
            logger.error(f"Configuration error for user {user_id}: {e}")
            raise LLMConfigurationError(LLMConfigFailure.INVALID) from None
        finally:
            db.close()

    @staticmethod
    def _get_provider_config(
        provider: LLMProvider,
    ) -> tuple[str, str | None, str | None] | None:
        """
        Get provider-specific configuration (model, api_key, base_url) with validation.

        Returns:
            Tuple of (model, api_key, base_url) if valid, None if validation fails.
        """
        provider_spec = spec(provider)
        if provider_spec.credential is LLMCredentialKind.AWS:
            # Bedrock has no `base_url`/`api_key` shape at all (SDK call, credentials via
            # the IAM chain — see `llm_bedrock.py`'s module docstring), so it does not fit
            # the env-prefix validation below, which assumes an HTTP endpoint and casts
            # `base_url` to `str()` unconditionally. Validated instead against the two
            # things that actually gate a Bedrock call: a model ID, and a region for
            # boto3 to construct the client against (`_client` in `llm_bedrock.py` raises
            # `BedrockNotConfiguredError` without one).
            from app.services.llm.bedrock_settings import env_region
            from app.services.llm.bedrock_settings import resolve_default_model

            model = resolve_default_model()
            if not env_region():
                logger.info("Bedrock provider configured but no AWS region set")
                return None
            return model, None, None

        prefix = provider_spec.env_prefix
        if prefix is None:
            logger.info(f"{provider.value} provider requires user-specific configuration via UI")
            return None

        # `<PREFIX>_MODEL_NAME` / `_BASE_URL` / `_API_KEY` (core/settings_providers.py).
        model = str(getattr(settings, f"{prefix}_MODEL_NAME"))
        api_key_value = (
            getattr(settings, f"{prefix}_API_KEY")
            if provider_spec.credential is LLMCredentialKind.API_KEY
            else None
        )
        api_key = str(api_key_value) if api_key_value else None
        if provider_spec.options_base_url is not None:
            # The endpoint is derived from the provider's options (Vertex: project, region).
            base_url_value = effective_base_url(provider, None, env_options(provider))
            if not base_url_value:
                logger.info(f"{provider.value} provider configured but its project is not set")
                return None
            base_url = base_url_value
        else:
            base_url = str(getattr(settings, f"{prefix}_BASE_URL"))

        # Validate model
        if not model or not model.strip():
            logger.info(f"{provider.value} provider configured but no model name set")
            return None

        # Shipped placeholders mean "not configured" (e.g., vLLM "gpt-oss")
        if model.strip() in provider_spec.env_placeholder_models:
            logger.info(f"{provider.value} provider configured but no valid model name set")
            return None

        if base_url in provider_spec.env_placeholder_urls:
            logger.info(
                f"{provider.value} provider configured but using default localhost endpoint (likely not available)"
            )
            return None

        # Validate API key if required
        if provider_spec.requires_api_key and (not api_key or not api_key.strip()):
            logger.info(f"{provider.value} provider configured but no API key set")
            return None

        return model, api_key, base_url

    @staticmethod
    def _resolve_system_provider() -> tuple[LLMProvider, str, str | None, str | None] | None:
        """``(provider, model, api_key, base_url)`` from the env settings, or ``None``.

        No I/O at all. ``LLM_PROVIDER`` alone is not enough: the provider also needs
        its credentials or endpoint (``_get_provider_config``) and an endpoint the
        client would accept.
        """
        from app.services.llm.llm_service import LLMService

        if not settings.LLM_PROVIDER or settings.LLM_PROVIDER.strip() == "":
            logger.info("No LLM provider configured (LLM_PROVIDER not set)")
            return None

        try:
            provider = LLMProvider(settings.LLM_PROVIDER)
        except ValueError as e:
            logger.warning(f"Invalid LLM provider '{settings.LLM_PROVIDER}': {e}")
            return None

        provider_config = LLMService._get_provider_config(provider)
        if provider_config is None:
            return None

        model, api_key, base_url = provider_config
        if not LLMService._endpoint_resolves(provider, base_url):
            logger.info(f"{provider.value} provider configured but no usable endpoint")
            return None
        return provider, model, api_key, base_url

    @staticmethod
    def create_from_system_settings() -> "LLMService | None":
        """Create LLMService from system settings"""
        from app.services.llm.llm_service import LLMService

        resolved = LLMService._resolve_system_provider()
        if resolved is None:
            return None

        provider, model, api_key, base_url = resolved

        window = 32768  # Conservative system default
        try:
            from app.db.base import SessionLocal
            from app.services.llm import llm_context_window

            db = SessionLocal()
            try:
                window = llm_context_window.effective_window(
                    db, provider=str(provider), base_url=base_url, model=model, declared=window
                )
            finally:
                db.close()
        except SQLAlchemyError as exc:  # a capability read must not break the fallback service
            logger.warning(
                "Context-window measurement unavailable for the system LLM: %s", exc, exc_info=True
            )

        try:
            config = LLMConfig(
                provider=provider,
                model=model,
                api_key=api_key,
                base_url=base_url,
                max_tokens=window,
                temperature=0.3,
            )

            logger.info(
                f"Created LLMService from system settings: {provider}/{model}, context_window={config.max_tokens}"
            )
            return LLMService(config)
        except (ValueError, TypeError, ImportError, OSError) as e:
            logger.exception(f"Failed to create LLMService from system settings: {e}")
            return None
