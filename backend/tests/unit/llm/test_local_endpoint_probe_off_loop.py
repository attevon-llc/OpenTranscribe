"""``_probe_local_endpoint`` resolves DNS (``resolve_pinned_target``), a blocking call.

FastAPI "Concurrency and async / await": blocking work in an ``async def`` goes to a
threadpool so the event loop keeps serving other requests.
"""

import asyncio

from app.api.endpoints.llm import llm_local_endpoints as mod
from app.utils import url_validation


def test_dns_resolution_runs_off_the_event_loop(monkeypatch):
    seen: list[bool] = []

    def fake_resolve(url, allow_private=False):
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        return None, "unresolvable"

    monkeypatch.setattr(url_validation, "resolve_pinned_target", fake_resolve)
    result = asyncio.run(mod._probe_local_endpoint(mod._LOCAL_ENDPOINT_TABLE[0]))

    assert result["reachable"] is False
    assert seen == [False], "resolve_pinned_target ran on the event loop"
