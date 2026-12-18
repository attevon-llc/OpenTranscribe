"""The one resolver for registry settings: the database, then ``.env``, then the coded default.

Decision D5 and contract C8 (``docs/design/repo-hardening/README.md``): a value a user set in
``.env`` is honoured after a setting moves to the admin tier. The order is the one
``AuthConfigService.get_effective_config`` already applied to the auth keys; this module applies
it to every key of ``settings_registry.REGISTRY`` and reports which source answered.

"Set in ``.env``" cannot be read from the settings attribute (a default and a ``.env`` value look
the same), nor from ``settings.model_fields_set``: the after-validators of ``Settings`` assign
derived defaults (``PKI_REVOCATION_SOFT_FAIL``, ``BEDROCK_REGION``, ``VERTEX_PROJECT_ID``,
``LDAP_USER_SEARCH_FILTER``), and pydantic records an assignment as "set". So
:func:`env_set_names` asks the settings class's own sources, pydantic-settings'
``EnvSettingsSource`` and ``DotEnvSettingsSource`` (docs: "Customise settings sources",
https://docs.pydantic.dev/latest/concepts/pydantic_settings/#customise-settings-sources), which
apply the class's ``model_config`` (``case_sensitive``, ``env_ignore_empty``, ``env_file``).
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING
from typing import Any

from pydantic import TypeAdapter
from pydantic import ValidationError
from pydantic_settings import DotEnvSettingsSource
from pydantic_settings import EnvSettingsSource

from app.core.config import settings
from app.core.env import env_is_set
from app.core.env import env_str
from app.core.exceptions import DomainError
from app.services.system import system_settings_service
from app.services.system.settings_registry import REGISTRY
from app.services.system.settings_registry import SettingSpec
from app.services.system.settings_registry import SettingStore

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class SettingSource(StrEnum):
    """Which tier answered a registry setting."""

    DATABASE = "database"
    ENV = "env"
    DEFAULT = "default"


@dataclass(frozen=True)
class ResolvedSetting:
    """A registry setting's effective value and where it came from."""

    spec: SettingSpec
    value: Any
    source: SettingSource


class UnknownSettingError(DomainError):
    """The name is not a registry setting."""

    status_code = 404


class SettingNotWritableError(DomainError):
    """The setting is not stored in ``system_settings``; its own page edits it."""

    status_code = 409


class InvalidSettingValueError(DomainError):
    """The value does not fit the setting's type."""

    status_code = 422


def _fields() -> dict[str, Any]:
    return type(settings).model_fields


@functools.cache
def env_set_names() -> frozenset[str]:
    """The registry names the environment or the ``.env`` file set (cached per process).

    The settings object is built once at start-up, so this is read once too; tests that change
    the environment call ``env_set_names.cache_clear()``.
    """
    cls = type(settings)
    found = set(EnvSettingsSource(cls)()) | set(DotEnvSettingsSource(cls)())
    fields = _fields()
    found |= {name for name in REGISTRY if name not in fields and env_is_set(name)}
    return frozenset(name for name in found if name in REGISTRY)


def _type_adapter(env_name: str) -> TypeAdapter[Any] | None:
    field = _fields().get(env_name)
    if field is None:
        return None
    return TypeAdapter(field.annotation)


def _parse_text(spec: SettingSpec, raw: str) -> Any:
    """A stored ``system_settings`` text as the settings field's type.

    Raises:
        ValueError: The text does not parse as that type.
    """
    adapter = _type_adapter(spec.env_name)
    if adapter is None:
        return raw
    # pydantic's lax mode parses a boolean from the same words AuthConfigService accepts
    # (true/false, 1/0, yes/no, on/off, t/f, y/n) and refuses anything else.
    try:
        return adapter.validate_python(raw)
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc


def _env_or_default(spec: SettingSpec, env_names: frozenset[str]) -> tuple[Any, SettingSource]:
    source = SettingSource.ENV if spec.env_name in env_names else SettingSource.DEFAULT
    if spec.env_name in _fields():
        return getattr(settings, spec.env_name), source
    return (env_str(spec.env_name) if source is SettingSource.ENV else ""), source


def _auth_config_value(db: Session, spec: SettingSpec) -> Any:
    from app.services.auth.auth_config_keys import DATA_TYPE_MAPPING
    from app.services.auth.auth_config_service import AuthConfigService

    assert spec.key is not None
    raw = AuthConfigService.get_config(db, spec.key)
    if raw is None:
        return None
    data_type = DATA_TYPE_MAPPING.get(spec.key, "string")
    return AuthConfigService._convert_value(raw, data_type, spec.key)


def _system_settings_value(db: Session, spec: SettingSpec) -> Any:
    assert spec.key is not None
    raw = system_settings_service.get_setting(db, spec.key)
    if raw is None:
        return None
    try:
        return _parse_text(spec, raw)
    except ValueError:
        logger.warning(
            "system_settings %s holds a value that does not parse as %s's type; "
            "using .env or the coded default",
            spec.key,
            spec.env_name,
        )
        return None


def _auth_mail_value(spec: SettingSpec, mail_config: Any) -> Any:
    """A column of the designated auth-mail config (the whole transport comes from it)."""
    if mail_config is None:
        return None
    assert spec.key is not None
    value = getattr(mail_config, spec.key)
    if spec.key == "encrypted_smtp_password" and value:
        from app.utils.encryption import SecretDecryptionError
        from app.utils.encryption import decrypt_api_key

        try:
            return decrypt_api_key(value) or ""
        except SecretDecryptionError:
            logger.exception("The designated auth-mail password does not decrypt; empty")
            return ""
    return "" if value is None else value


def _load_mail_config(db: Session) -> Any:
    from app.services.auth.email_service import load_auth_mail_config

    return load_auth_mail_config(db)


_UNSET = object()


def _stored_value(db: Session, spec: SettingSpec, mail_config: Any = _UNSET) -> Any:
    if spec.store is SettingStore.AUTH_CONFIG:
        return _auth_config_value(db, spec)
    if spec.store is SettingStore.SYSTEM_SETTINGS:
        return _system_settings_value(db, spec)
    if spec.store is SettingStore.AUTH_MAIL:
        config = _load_mail_config(db) if mail_config is _UNSET else mail_config
        return _auth_mail_value(spec, config)
    return None


def _resolve(
    db: Session, spec: SettingSpec, env_names: frozenset[str], mail_config: Any = _UNSET
) -> ResolvedSetting:
    stored = _stored_value(db, spec, mail_config)
    if stored is not None:
        return ResolvedSetting(spec, stored, SettingSource.DATABASE)
    value, source = _env_or_default(spec, env_names)
    return ResolvedSetting(spec, value, source)


def _spec(env_name: str) -> SettingSpec:
    spec = REGISTRY.get(env_name)
    if spec is None:
        raise UnknownSettingError("Unknown setting")
    return spec


def resolve_setting(db: Session, env_name: str) -> ResolvedSetting:
    """The effective value of one registry setting: database, then ``.env``, then default.

    Raises:
        UnknownSettingError: ``env_name`` is not a registry setting.
    """
    return _resolve(db, _spec(env_name), env_set_names())


def resolve_settings(db: Session, env_names: Iterable[str] | None = None) -> list[ResolvedSetting]:
    """Resolve many registry settings (all of them by default), in registry order.

    The auth-mail designation is read once for the whole batch.
    """
    specs = (
        [_spec(name) for name in env_names] if env_names is not None else list(REGISTRY.values())
    )
    env_names_set = env_set_names()
    mail_config = (
        _load_mail_config(db) if any(s.store is SettingStore.AUTH_MAIL for s in specs) else None
    )
    return [_resolve(db, spec, env_names_set, mail_config) for spec in specs]


def set_registry_value(db: Session, env_name: str, value: Any) -> ResolvedSetting:
    """Store an admin's value for a ``system_settings`` registry setting.

    Raises:
        UnknownSettingError: not a registry setting.
        SettingNotWritableError: stored elsewhere (auth config, mail designation) or not at all.
        InvalidSettingValueError: the value does not fit the setting's type.
    """
    spec = _spec(env_name)
    if spec.store is not SettingStore.SYSTEM_SETTINGS or spec.key is None:
        raise SettingNotWritableError(
            "This setting is not stored in system settings; its own settings page edits it"
        )
    adapter = _type_adapter(spec.env_name)
    if adapter is not None:
        try:
            value = adapter.validate_python(value)
        except ValidationError as exc:
            raise InvalidSettingValueError("The value does not fit this setting's type") from exc
    system_settings_service.set_setting(db, spec.key, value, f"Admin value for {spec.env_name}")
    return resolve_setting(db, env_name)


def clear_registry_value(db: Session, env_name: str) -> ResolvedSetting:
    """Remove the stored value, so ``.env`` or the coded default applies again.

    Raises:
        UnknownSettingError: not a registry setting.
        SettingNotWritableError: not stored in ``system_settings``.
    """
    spec = _spec(env_name)
    if spec.store is not SettingStore.SYSTEM_SETTINGS or spec.key is None:
        raise SettingNotWritableError(
            "This setting is not stored in system settings; its own settings page edits it"
        )
    system_settings_service.delete_setting(db, spec.key)
    return resolve_setting(db, env_name)
