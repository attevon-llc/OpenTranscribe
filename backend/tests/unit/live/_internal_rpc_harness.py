"""A real ``LiveControlService`` over a loopback channel, shared by the no-database RPC tests.

The server is the real one (``build_server``: secret interceptor, bounds); only the database
session is a recorder, so the paths past the token check can be driven without Postgres.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import grpc
import pytest
from grpc import aio

from app.internal_rpc.server import build_server
from app.internal_rpc.servicer import LiveControlServicer
from app.services.live.tokens import LiveTokenClaims

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    from sqlalchemy.orm import Session

SECRET = "s3cret-value"
ENGINE = "engine-a"
SID = "0190c9a2-0000-7000-8000-0000000000aa"


class FakeDb:
    """Counts commits; stands in for the one session a call opens."""

    commits = 0

    def commit(self) -> None:
        self.commits += 1


class FakeScope:
    """Stands in for ``session_scope``: one fake session per call."""

    def __init__(self) -> None:
        self.db = FakeDb()

    @contextlib.contextmanager
    def __call__(self) -> Iterator[FakeDb]:
        yield self.db


@contextlib.asynccontextmanager
async def serving(scope: FakeScope) -> AsyncIterator[aio.Channel]:
    """A channel to a started server whose database sessions come from ``scope``."""
    executor = ThreadPoolExecutor(max_workers=2)
    server = build_server(
        SECRET,
        LiveControlServicer(executor, cast("Callable[[], AbstractContextManager[Session]]", scope)),
        4,
    )
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        async with aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            yield channel
    finally:
        await server.stop(None)
        executor.shutdown(wait=True)


def auth(secret: str = SECRET, engine: str | None = ENGINE) -> tuple[tuple[str, str], ...]:
    """The metadata an engine's call carries: the secret and, unless ``None``, its name."""
    named = () if engine is None else (("ot-engine-name", engine),)
    return (("authorization", f"Bearer {secret}"), *named)


def claims(**override: Any) -> LiveTokenClaims:
    """Claims of a valid token for ``ENGINE`` and ``SID``; ``override`` replaces fields."""
    now = int(time.time())
    base = LiveTokenClaims(
        sub="u-1",
        sid=SID,
        fid="f-1",
        eng=ENGINE,
        jti="j-1",
        iat=now,
        nbf=now,
        exp=now + 60,
        lang="en",
        engs=("parakeet",),
        max_s=7200,
        vp=True,
        idp="name_unconfirmed",
        txt="live",
        fk="ab" * 16,
    )
    return replace(base, **override)


async def code_of(call: Awaitable[Any]) -> grpc.StatusCode:
    """The status a unary call fails with."""
    with pytest.raises(aio.AioRpcError) as caught:
        await call
    return caught.value.code()


async def stream_code_of(call: AsyncIterator[Any]) -> grpc.StatusCode:
    """The status a response-streaming call fails with."""
    with pytest.raises(aio.AioRpcError) as caught:
        async for _ in call:
            pass
    return caught.value.code()
