"""``_test_oidc_connection`` validates the URL (DNS lookup) before its async fetch.

FastAPI "Concurrency and async / await": that blocking lookup must not run on the loop.
"""

import asyncio

from app.api.endpoints.auth.auth_config_connection_tests import _test_oidc_connection
from app.core.exceptions import DomainError
from app.utils import url_validation


def test_outbound_url_validation_runs_off_the_event_loop(monkeypatch):
    seen: list[bool] = []

    def fake_assert(url, **kwargs):
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        raise DomainError("blocked")

    monkeypatch.setattr(url_validation, "assert_safe_outbound_url", fake_assert)
    result = asyncio.run(_test_oidc_connection({"oidc_discovery_url": "https://idp.example/x"}))

    assert result.success is False

    assert seen == [False], "assert_safe_outbound_url ran on the event loop"
