"""Registry of protected-media providers: sites that need a login before media can be fetched.

A provider claims URLs it understands, looks up their metadata and downloads them with the
credentials the user supplied or stored. Providers live as modules in
``app.services.media_sources.protected_media_plugins``; a module registers one with a module-level
``provider`` object or a ``get_provider()`` factory (``provider`` wins, a module with neither
is ignored). :data:`registry` discovers them on first use and keeps them until the admin
reload calls :meth:`ProviderRegistry.reload`. Nothing is discovered at import time, so
importing a plugin before this module cannot leave the registry empty.
"""

from __future__ import annotations

import contextlib
import importlib
import inspect
import logging
import pkgutil
import threading
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from types import ModuleType

from app.schemas.protected_media import ProtectedMediaAuthConfig
from app.services.media_sources.protected_media_protocol import ProtectedMediaProvider
from app.services.media_sources.protected_media_types import MediaRequest

logger = logging.getLogger(__name__)

PLUGIN_PACKAGE = "app.services.media_sources.protected_media_plugins"


@contextlib.contextmanager
def _skip_on_error(message: str, *args: object) -> Iterator[None]:
    """Log a failure with its traceback and carry on, so one bad plugin cannot stop the rest."""
    try:
        yield
    except Exception as exc:
        logger.warning(f"{message}: %s", *args, exc, exc_info=True)


def _declared_provider(module: ModuleType) -> ProtectedMediaProvider | None:
    """What one plugin module registers, if anything."""
    declared: ProtectedMediaProvider | None = getattr(module, "provider", None)
    if declared is not None:
        return declared
    factory = getattr(module, "get_provider", None)
    if not callable(factory):
        return None
    with _skip_on_error("Protected-media plugin %s: get_provider() failed", module.__name__):
        built: ProtectedMediaProvider | None = factory()
        return built
    return None


def _plugin_modules() -> Iterator[ModuleType]:
    """Every importable module of the plugin package, looked up by dotted name on each call."""
    try:
        package = importlib.import_module(PLUGIN_PACKAGE)
    except ImportError:
        logger.info("No protected-media plugin package available")
        return
    search_path = getattr(package, "__path__", None)
    if search_path is None:
        logger.warning("%s is not a package; no protected-media plugins loaded", PLUGIN_PACKAGE)
        return
    for found in pkgutil.iter_modules(search_path, f"{PLUGIN_PACKAGE}."):
        with _skip_on_error("Failed to import protected-media plugin %s", found.name):
            yield importlib.import_module(found.name)


def discover_plugins() -> list[ProtectedMediaProvider]:
    """The providers registered by the modules of the plugin package."""
    declared = (_declared_provider(module) for module in _plugin_modules())
    return [provider for provider in declared if provider is not None]


def _describe_login(
    provider: ProtectedMediaProvider, user_id: int | None
) -> ProtectedMediaAuthConfig | None:
    """The provider's login form, or None when it has no ``get_public_auth_config`` to ask."""
    describe = getattr(provider, "get_public_auth_config", None)
    if not callable(describe):
        return None
    accepts_user = "user_id" in inspect.signature(describe).parameters
    form: ProtectedMediaAuthConfig | None = (
        describe(user_id=user_id) if accepts_user else describe()
    )
    return form


class ProviderRegistry:
    """The providers a deployment has, found lazily and asked in discovery order."""

    def __init__(self, discover: Callable[[], Iterable[ProtectedMediaProvider]]) -> None:
        self._discover = discover
        self._found: tuple[ProtectedMediaProvider, ...] | None = None
        self._lock = threading.Lock()

    def providers(self) -> tuple[ProtectedMediaProvider, ...]:
        """Every registered provider; the first call discovers them."""
        with self._lock:
            if self._found is None:
                self._found = tuple(self._discover())
            return self._found

    def reload(self) -> None:
        """Forget what was discovered so the next lookup finds the plugins afresh."""
        with self._lock:
            self._found = None

    def provider_for(self, request: MediaRequest) -> ProtectedMediaProvider | None:
        """The first provider that claims the request's URL, or None.

        A provider that fails while deciding is logged and treated as declining, so one broken
        plugin cannot block the others or the yt-dlp fallback.
        """
        for candidate in self.providers():
            with _skip_on_error(
                "Ignoring protected-media provider %s for %s after an error",
                type(candidate).__name__,
                request.url,
            ):
                if candidate.can_handle(request):
                    return candidate
        return None

    def auth_configs(self, user_id: int | None = None) -> list[ProtectedMediaAuthConfig]:
        """The public login-form description of every provider that has one.

        A provider that raises is logged and skipped; no credential is ever included.

        Args:
            user_id: The requesting user, passed only to providers that accept ``user_id``.
        """
        forms: list[ProtectedMediaAuthConfig] = []
        for provider in self.providers():
            with _skip_on_error(
                "get_public_auth_config failed for provider %s", type(provider).__name__
            ):
                form = _describe_login(provider, user_id)
                if form:
                    forms.append(form)
        return forms


registry = ProviderRegistry(discover_plugins)
