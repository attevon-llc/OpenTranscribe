"""Application Default Credentials access tokens for Vertex AI (``AuthScheme.GCP_ADC``).

Vertex's OpenAI-compatible endpoint accepts only Google Cloud auth: the bearer is an OAuth
access token minted from Application Default Credentials, not an API key, and it lives one hour
(https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/openai). ``google-auth`` owns
the credential lookup (``GOOGLE_APPLICATION_CREDENTIALS``, a gcloud login, or the metadata
server on GCE/GKE/Cloud Run) and the refresh protocol
(https://googleapis.dev/python/google-auth/latest/user-guide.html), so this module is only the
policy around it:

* **Process-wide.** ADC is this *server's* identity, the same for every user, and ``LLMService``
  instances are built per call, so the credentials and their cached token live in one
  :class:`AdcTokenSource` for the process rather than one per service. (The plan scoped the
  cache to the service instance; that would mint a token per request.)
* **One refresh at a time.** Concurrent callers wait on a lock and then read the fresh token; a
  refresh happens only when ``credentials.token_state`` says the token is stale or invalid
  (``valid``/``expired`` are deprecated since google-auth 2.24).
* **Lazy, bounded, failure-cached.** Nothing resolves at import. Every HTTP call google-auth
  makes goes through :class:`_BoundedRequest`, so none can hang for its 120 s default. A failure
  is remembered for :data:`FAILURE_TTL_S` so an unconfigured server does not probe the metadata
  server on every request.
* **Never in a message.** A token is only ever returned from :meth:`AdcTokenSource.token` for the
  ``Authorization`` header. Errors carry fixed sentences; the underlying exception is logged by
  class name only, because google-auth messages can quote URLs and response bodies.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import google.auth
from google.auth.credentials import Credentials
from google.auth.credentials import TokenState
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request

from app.core.exceptions import LLMUnavailableError

logger = logging.getLogger(__name__)

#: The scope Vertex AI's generative endpoints require.
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

#: Seconds a failed lookup or refresh is remembered before the next attempt.
FAILURE_TTL_S = 30.0

#: Upper bound, in seconds, for any single request google-auth makes while resolving or
#: refreshing credentials (its own default is 120).
REQUEST_TIMEOUT_S = 10

_NOT_CONFIGURED = (
    "Google Cloud credentials were not found on this server. Set GOOGLE_APPLICATION_CREDENTIALS "
    "to a service-account key file, or run the server where Application Default Credentials "
    "are available (GCE, GKE, Cloud Run)."
)
_REFRESH_FAILED = (
    "A Google Cloud access token could not be obtained with this server's credentials."
)


class AdcCredentialsError(LLMUnavailableError):
    """Application Default Credentials are missing or could not mint a token.

    ``str()`` is one of two fixed sentences, safe to show a user; the cause is logged by class
    name only.
    """


class _BoundedRequest(Request):
    """google-auth's ``requests`` transport with a short default timeout on every call."""

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: Any = None,
        headers: Any = None,
        timeout: float = REQUEST_TIMEOUT_S,
        **kwargs: Any,
    ) -> Any:
        return super().__call__(url, method, body, headers, timeout=timeout, **kwargs)


def _default_credentials() -> Credentials:
    """The server's Application Default Credentials, scoped for Vertex AI."""
    credentials, _project = google.auth.default(scopes=[CLOUD_PLATFORM_SCOPE])
    return credentials


class AdcTokenSource:
    """Mints and caches one OAuth access token from Application Default Credentials.

    Args:
        resolver: Returns the credentials; ``google.auth.default`` by default (tests inject a
            stub so no metadata-server probe or file read happens).
        clock: Monotonic seconds, for the failure cache.
    """

    def __init__(
        self,
        resolver: Callable[[], Credentials] = _default_credentials,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Build an empty source; nothing is resolved until the first :meth:`token` call."""
        self._resolver = resolver
        self._clock = clock
        self._lock = threading.Lock()
        self._credentials: Credentials | None = None
        self._failed: tuple[float, AdcCredentialsError] | None = None

    def token(self) -> str:
        """A valid access token, refreshed first if it is stale.

        Raises:
            AdcCredentialsError: No credentials, or the refresh failed (fixed message).
        """
        with self._lock:
            if self._failed is not None:
                failed_at, error = self._failed
                if self._clock() - failed_at < FAILURE_TTL_S:
                    raise error
                self._failed = None
            try:
                credentials = self._credentials or self._resolve()
                if credentials.token_state is not TokenState.FRESH:
                    credentials.refresh(_BoundedRequest())
            except AdcCredentialsError as exc:
                self._failed = (self._clock(), exc)
                raise
            except (GoogleAuthError, OSError) as exc:
                logger.warning("Google Cloud token refresh failed: %s", type(exc).__name__)
                error = AdcCredentialsError(_REFRESH_FAILED)
                self._failed = (self._clock(), error)
                raise error from None
            token = credentials.token
        if not token:
            raise AdcCredentialsError(_REFRESH_FAILED)
        return str(token)

    def _resolve(self) -> Credentials:
        try:
            self._credentials = self._resolver()
        except (GoogleAuthError, OSError, ValueError) as exc:
            logger.warning("Google Cloud credentials not found: %s", type(exc).__name__)
            raise AdcCredentialsError(_NOT_CONFIGURED) from None
        return self._credentials

    def status(self) -> bool:
        """Whether a token can be obtained right now (never raises)."""
        try:
            self.token()
        except AdcCredentialsError:
            return False
        return True


#: The one source every Vertex request in this process uses.
default_token_source = AdcTokenSource()
