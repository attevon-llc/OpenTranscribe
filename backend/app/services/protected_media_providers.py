"""Registry of protected-media providers: sites that need a login before media can be fetched.

A provider claims URLs it understands, looks up their metadata and downloads them with the
credentials the user supplied or stored. Providers live as modules in
``app.services.protected_media_plugins`` and are discovered once, at import time, by
:func:`_load_providers`. :func:`get_protected_media_auth_config` aggregates the host names and
form fields the upload dialog needs; it never returns a credential.

The ``ProtectedMediaProvider`` protocol is defined before the registry is built because the
plugins import it from here while this module imports the plugins.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from collections.abc import Callable
from typing import Any
from typing import Protocol

logger = logging.getLogger(__name__)

_PLUGIN_PACKAGE = "app.services.protected_media_plugins"


class ProtectedMediaProvider(Protocol):
    """A media site that requires authentication to read or download."""

    def can_handle(self, url: str, user_id: int | None = None) -> bool:
        """Return True when this provider is responsible for ``url``."""
        ...

    def extract_info(
        self,
        url: str,
        username: str | None = None,
        password: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Look up metadata without downloading.

        Returns:
            A yt-dlp-like dictionary that always has ``id``, ``title`` and ``extractor``.
        """
        ...

    def download(
        self,
        url: str,
        output_path: str,
        progress_callback: Callable[[int, str], None] | None = None,
        username: str | None = None,
        password: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any]:
        """Download the media into the ``output_path`` directory.

        Returns:
            ``{"file_path", "filename", "info"}``.
        """
        ...

    def get_public_auth_config(self, user_id: int | None = None) -> dict[str, Any]:
        """Describe the login form for this provider without exposing any secret.

        Returns:
            ``{"hosts": [...], "auth_type": str, "fields": [{"name", "label", "type"}, ...]}``,
            or an empty dictionary when the provider has nothing to offer the user.
        """
        ...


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


def get_protected_media_auth_config(user_id: int | None = None) -> list[dict[str, Any]]:
    """Collect the public login-form description of every registered provider.

    Providers without a callable ``get_public_auth_config`` and providers that return an empty
    description are left out. A provider that raises is logged and skipped.

    Args:
        user_id: The requesting user, passed only to providers that accept ``user_id``.

    Returns:
        One description per contributing provider, in registry order.
    """
    configs: list[dict[str, Any]] = []
    for provider in PROTECTED_MEDIA_PROVIDERS:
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


PROTECTED_MEDIA_PROVIDERS: list[ProtectedMediaProvider] = _load_providers()
