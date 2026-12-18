"""Bounded retry delays for work waiting on an engine role.

The delay is Celery's own exponential backoff with full jitter
(``celery.utils.time.get_exponential_backoff_interval``, the function behind the documented
``retry_backoff`` / ``retry_backoff_max`` / ``retry_jitter`` task options:
https://docs.celeryq.dev/en/v5.5.3/userguide/tasks.html#automatic-retry-for-known-exceptions).
Full jitter is the variant the AWS Architecture Blog measured as spreading a retrying crowd best
(https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/), and the Google SRE
book prescribes it with a retry budget so an outage is not amplified by its own clients
(https://sre.google/sre-book/handling-overload/, "Handling retries").

Celery's ``autoretry_for`` cannot honour a server's ``Retry-After`` (RFC 9110 section 10.2.3),
so the tasks call ``self.retry(countdown=policy.delay(...))`` themselves: the engine's value is a
floor under the jittered delay, bounded by ``retry_after_max_s``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from celery.utils.time import get_exponential_backoff_interval

from app.core.constants.engine_roles import ENGINE_ROLE_MAX_RETRIES
from app.core.constants.engine_roles import ENGINE_ROLE_RETRY_AFTER_MAX_S
from app.core.constants.engine_roles import ENGINE_ROLE_RETRY_BASE_S
from app.core.constants.engine_roles import ENGINE_ROLE_RETRY_CAP_S


@dataclass(frozen=True)
class RetryPolicy:
    """How long, and how often, a task retries an engine role that is not serving.

    Attributes:
        base_s: The first nominal delay; it doubles per retry.
        cap_s: The largest nominal delay (Celery's ``retry_backoff_max``).
        max_retries: Retries before the task is parked as waiting.
        retry_after_max_s: The longest ``Retry-After`` taken at its word.
    """

    base_s: int = ENGINE_ROLE_RETRY_BASE_S
    cap_s: int = ENGINE_ROLE_RETRY_CAP_S
    max_retries: int = ENGINE_ROLE_MAX_RETRIES
    retry_after_max_s: int = ENGINE_ROLE_RETRY_AFTER_MAX_S

    def can_retry(self, retries: int) -> bool:
        """Whether retry number ``retries`` (0-based, ``self.request.retries``) is allowed."""
        return retries < self.max_retries

    def delay(self, retries: int, retry_after_s: float | None = None) -> int:
        """Seconds before retry number ``retries``: full jitter, never below ``Retry-After``."""
        jittered = int(
            get_exponential_backoff_interval(self.base_s, retries, self.cap_s, full_jitter=True)
        )
        if retry_after_s is None or retry_after_s <= 0:
            return jittered
        return max(jittered, math.ceil(min(retry_after_s, self.retry_after_max_s)))


DEFAULT_POLICY = RetryPolicy()
