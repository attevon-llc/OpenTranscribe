"""Registry of protected-media providers: sites that need a login before media can be fetched.

A provider claims URLs it understands, looks up their metadata and downloads them with the
credentials the user supplied or stored. Providers live as modules in
``app.services.protected_media_plugins`` and are discovered on first use by
:func:`get_protected_media_providers`, which caches the result until the admin reload clears it
(``get_protected_media_providers.cache_clear()``). Nothing is discovered at import time, so
importing a plugin before this module cannot leave the registry empty.
:func:`get_protected_media_auth_config` aggregates the host names and form fields the upload
dialog needs; it never returns a credential.
"""

from __future__ import annotations

import functools
import importlib
import inspect
import logging
import pkgutil
from typing import Any

from app.schemas.protected_media import ProtectedMediaAuthConfig
from app.services.protected_media_protocol import ProtectedMediaProvider

logger = logging.getLogger(__name__)

_PLUGIN_PACKAGE = "app.services.protected_media_plugins"


def _providers_from_module(module: Any) -> list[ProtectedMediaProvider]:
    """Collect what one plugin module registers.

    A module-level ``provider`` wins and ``get_provider()`` is then never called.
    """
    provider = getattr(module, "provider", None)
    if provider is not None:
        return [provider]
    factory = getattr(module, "get_provider", None)
    if not callable(factory):
        return []
    try:
        built = factory()
    except Exception:
        logger.warning(
            "Protected-media plugin %s: get_provider() failed", module.__name__, exc_info=True
        )
        return []
    return [] if built is None else [built]


def _load_providers() -> list[ProtectedMediaProvider]:
    """Import every module of the plugin package and collect the providers they register.

    The package is imported by its dotted name on every call. A plugin that fails to import
    or to build its provider is logged and skipped so one bad plugin cannot empty the registry.
    """
    try:
        package = importlib.import_module(_PLUGIN_PACKAGE)
    except ImportError:
        logger.info("No protected-media plugin package available")
        return []

    search_path = getattr(package, "__path__", None)
    if search_path is None:
        logger.warning("%s is not a package; no protected-media plugins loaded", _PLUGIN_PACKAGE)
        return []

    providers: list[ProtectedMediaProvider] = []
    for info in pkgutil.iter_modules(search_path, f"{_PLUGIN_PACKAGE}."):
        try:
            module = importlib.import_module(info.name)
        except Exception:
            logger.warning("Failed to import protected-media plugin %s", info.name, exc_info=True)
            continue
        providers.extend(_providers_from_module(module))
    return providers


@functools.cache
def get_protected_media_providers() -> tuple[ProtectedMediaProvider, ...]:
    """The registered providers, discovered on the first call and cached after that."""
    return tuple(_load_providers())


def __getattr__(name: str) -> Any:
    """Serve ``PROTECTED_MEDIA_PROVIDERS`` lazily, so reading it never loads plugins at import."""
    if name == "PROTECTED_MEDIA_PROVIDERS":
        return get_protected_media_providers()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_protected_media_auth_config(
    user_id: int | None = None,
) -> list[ProtectedMediaAuthConfig]:
    """Collect the public login-form description of every registered provider.

    Providers without a callable ``get_public_auth_config`` and providers that return nothing
    are left out. A provider that raises is logged and skipped.

    Args:
        user_id: The requesting user, passed only to providers that accept ``user_id``.

    Returns:
        One description per contributing provider, in registry order.
    """
    configs: list[ProtectedMediaAuthConfig] = []
    for provider in get_protected_media_providers():
        try:
            getter = getattr(provider, "get_public_auth_config", None)
            if not callable(getter):
                continue
            if "user_id" in inspect.signature(getter).parameters:
                config = getter(user_id=user_id)
            else:
                config = getter()
            if config:
                configs.append(config)
        except Exception:
            logger.warning(
                "get_public_auth_config failed for provider %s",
                type(provider).__name__,
                exc_info=True,
            )
    return configs
