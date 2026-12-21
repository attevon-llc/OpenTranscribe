"""One bounded retry for ``page.goto`` / ``page.reload`` that Chromium cancels with ERR_NETWORK_CHANGED.

Chromium's network change notifier watches the host's interfaces and addresses (netlink on
Linux) and cancels in-flight loads with ``net::ERR_NETWORK_CHANGED`` whenever one appears or
disappears. This host starts and stops docker compose projects (bridge networks, veth pairs)
many times an hour while e2e shards run, so a navigation sometimes dies for a reason that has
nothing to do with the app (defect D-043: ``test_about_dialog``'s own reload, the watch-sources
tabs, the privacy keyboard test).

There is no supported way to switch the notifier off: Chromium's ``net/base/address_tracker_linux.cc``
and ``network_change_notifier_linux.cc`` read no command-line switch or feature flag, and
``NetworkChangeNotifier::SetTestNotificationsOnly`` is a C++ test hook, not a switch
(https://chromium.googlesource.com/chromium/src.git/+/main/net/base/network_change_notifier.h).
Playwright's launch ``args`` only forward switches Chromium itself reads
(https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch).

So the one thing left is to repeat the navigation once. The retry is deliberately narrow:
only a Playwright ``Error`` whose message names ``net::ERR_NETWORK_CHANGED``, only ``goto`` and
``reload`` (idempotent loads), at most ``MAX_ATTEMPTS`` calls in total. A refused connection, a
DNS failure, a timeout or a persistent network change is raised on the spot, so a real network
failure of the app still fails the test. Each retry is logged.

The error class is passed in (``install(Page, playwright.sync_api.Error)`` in ``conftest.py``)
rather than imported here, so the retry logic loads without playwright: its unit test runs in the
gate's test image, which deliberately carries no playwright (D-055).
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable
from typing import Any

NETWORK_CHANGED = "net::ERR_NETWORK_CHANGED"
#: Total calls per navigation: the first try plus one retry.
MAX_ATTEMPTS = 2
#: Let the interface churn settle before the second try.
RETRY_DELAY_SECONDS = 1.0
PATCHED_METHODS = ("goto", "reload")
_MARKER = "_ot_network_change_retry"

_log = logging.getLogger(__name__)
_sleep = time.sleep


def is_network_changed(error: BaseException, error_class: type[BaseException]) -> bool:
    """True only for an ``error_class`` error that reports Chromium's ERR_NETWORK_CHANGED."""
    return isinstance(error, error_class) and NETWORK_CHANGED in str(error)


def _with_retry(method: Callable[..., Any], error_class: type[BaseException]) -> Callable[..., Any]:
    @functools.wraps(method)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        attempt = 1
        while True:
            try:
                return method(*args, **kwargs)
            except error_class as error:
                if attempt >= MAX_ATTEMPTS or not is_network_changed(error, error_class):
                    raise
                _log.warning(
                    "%s hit %s (attempt %d of %d), retrying once: %s",
                    method.__name__,
                    NETWORK_CHANGED,
                    attempt,
                    MAX_ATTEMPTS,
                    error,
                )
            _sleep(RETRY_DELAY_SECONDS)
            attempt += 1

    setattr(wrapper, _MARKER, True)
    return wrapper


def install(page_class: type, error_class: type[BaseException]) -> None:
    """Wrap ``goto`` and ``reload`` on ``page_class`` once (a second call changes nothing).

    ``error_class`` is the type the page raises for a failed navigation (Playwright's ``Error``).
    """
    for name in PATCHED_METHODS:
        method = getattr(page_class, name)
        if not getattr(method, _MARKER, False):
            setattr(page_class, name, _with_retry(method, error_class))
