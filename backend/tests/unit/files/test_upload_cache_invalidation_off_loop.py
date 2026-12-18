"""The upload handler must not run its synchronous Redis call on the event loop.

FastAPI "Concurrency and async / await": a blocking call in an ``async def`` path
operation stalls every other request; it belongs in a threadpool.
"""

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

from app.api.deps_context import RequestContext
from app.api.endpoints import files as files_pkg
from app.models.user import User


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def test_cache_invalidation_runs_off_the_event_loop(monkeypatch):
    seen: list[bool] = []

    from app.services.system import redis_cache_service

    monkeypatch.setattr(
        redis_cache_service.redis_cache,
        "invalidate_user_files",
        lambda user_id: seen.append(_on_event_loop()),
    )
    monkeypatch.setattr(files_pkg, "require_processing_allowed", lambda *a, **k: None)
    monkeypatch.setattr(
        files_pkg,
        "process_file_upload",
        AsyncMock(return_value=SimpleNamespace(uuid="u", __dict__={})),
    )
    monkeypatch.setattr(files_pkg, "jsonable_encoder", lambda obj: {})

    request = MagicMock()
    request.headers = {}
    user = cast(User, SimpleNamespace(id=1))
    ctx = cast(RequestContext, SimpleNamespace(user=user, org_id=None))
    asyncio.run(files_pkg.upload_media_file(request, ctx, user, file=MagicMock(), db=MagicMock()))

    assert seen == [False], "invalidate_user_files ran on the event loop"
