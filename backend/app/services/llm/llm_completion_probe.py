"""The one-token completion that proves the CHOSEN model answers, for "Test connection".

Listing ``/models`` proves the server is up and the credential is accepted; it says nothing
about the model the user typed, so a misspelt name or a model that fails on every request still
read "Connected". This asks the model for a single token through the same request shape a real
turn uses. Like the models probe it uses a one-off pinned session with no retry adapter: a test
that quietly retries a 500 three times reports the wrong thing.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from typing import Any

from app.core.enums import LLMTestReason
from app.services.llm.llm_connection_check import reason_for_status
from app.services.llm.llm_types import ConnectionCheck
from app.services.llm.llm_types import LLMHost

logger = logging.getLogger(__name__)

#: Seconds. A local server may have to load the model into memory before its first token.
COMPLETION_PROBE_TIMEOUT = 30


class LLMCompletionProbeMixin(LLMHost):
    """The completion probe (mixed into ``LLMService`` through ``LLMHealthMixin``)."""

    if TYPE_CHECKING:

        def _resolve_endpoint(self) -> str: ...

        def _prepare_payload(
            self, messages: list[dict[str, str]], **kwargs: Any
        ) -> dict[str, Any]: ...

    def _probe_completion(self) -> ConnectionCheck:
        """Ask the configured model for one token; name the class of failure if it will not answer.

        An empty reply still counts as an answer: a reasoning model can spend its single token
        on thought and return no text, and the HTTP 200 already shows it accepted the request.

        Raises:
            Exception: A transport failure (timeout, refused connection); the caller classifies
                it with the same mapping as the models probe.
        """
        # Imported here, like the models probe: the pinning helpers are patched at their source.
        from app.core.config import settings
        from app.utils.url_validation import pinned_requests_session
        from app.utils.url_validation import resolve_pinned_target

        url = self._resolve_endpoint()
        target, reason = resolve_pinned_target(
            url, allow_private=settings.LLM_ALLOW_PRIVATE_ENDPOINTS
        )
        if target is None:
            logger.warning("Completion probe blocked for %s: %s", url, reason)
            return ConnectionCheck(
                False,
                "Connection failed: the endpoint must be a publicly reachable http(s) address.",
                LLMTestReason.ENDPOINT_BLOCKED,
            )

        payload = self._prepare_payload([{"role": "user", "content": "Hi"}], max_tokens=1)
        with pinned_requests_session(target) as session:
            response = session.post(
                target.url,
                json=payload,
                headers={**self._get_headers(), **target.headers},
                timeout=COMPLETION_PROBE_TIMEOUT,
                allow_redirects=False,
            )
        if response.status_code == 200:
            return ConnectionCheck(
                True, "Connection successful - the model answered a test request"
            )
        logger.info("Completion probe answered HTTP %s", response.status_code)
        return ConnectionCheck(
            False,
            "The server is reachable, but the model did not accept a test request "
            f"(HTTP {response.status_code}).",
            reason_for_status(response.status_code),
        )
