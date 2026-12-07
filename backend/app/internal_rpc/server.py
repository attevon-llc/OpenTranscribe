"""The internal control server: ``python -m app.internal_rpc`` (plan section 3.5).

Serves ``LiveControlService`` on the internal network only: compose publishes no port for it and
the engine reaches it as ``internal-rpc:8720``. Every bound the docs ask a gRPC server to have is
set: concurrent RPCs, message size, keepalive, a database thread pool smaller than the SQL pool,
and a grace period on stop.

gRPC Python docs: https://grpc.github.io/grpc/python/grpc_asyncio.html
"""

from __future__ import annotations

import asyncio
import logging
import signal
from concurrent.futures import ThreadPoolExecutor

from grpc import aio

from app.engine_client._gen import engine_pb2_grpc as pb_grpc
from app.engine_client.http_auth import engine_secret
from app.internal_rpc.auth import InternalSecretInterceptor
from app.internal_rpc.servicer import LiveControlServicer
from app.services.live.engine_pick import engine_name

logger = logging.getLogger(__name__)

PORT = 8720
#: Blocking database calls in flight; equal to DB_POOL_SIZE in docker-compose.yml, so a call
#: never waits for a connection.
DB_THREADS = 4
#: Calls accepted at once; the rest are refused ``RESOURCE_EXHAUSTED`` instead of queueing.
MAX_CONCURRENT_RPCS = 16
#: ``SessionEnded`` carries the tail segments of a session; the 4 MiB default is too small.
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
STOP_GRACE_S = 10.0


def build_server(
    secret: str, servicer: pb_grpc.LiveControlServiceServicer, max_concurrent_rpcs: int
) -> aio.Server:
    """The configured server; the caller binds a port and starts it."""
    server = aio.server(
        interceptors=(InternalSecretInterceptor(secret),),
        maximum_concurrent_rpcs=max_concurrent_rpcs,
        options=(
            ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
            ("grpc.max_send_message_length", MAX_MESSAGE_BYTES),
            ("grpc.keepalive_time_ms", 30_000),
            ("grpc.keepalive_timeout_ms", 10_000),
            ("grpc.http2.min_ping_interval_without_data_ms", 10_000),
        ),
    )
    pb_grpc.add_LiveControlServiceServicer_to_server(servicer, server)
    return server


async def serve() -> None:
    """Run until SIGTERM or SIGINT, then stop with a grace period.

    Raises:
        RuntimeError: No internal secret is configured (the server would allow every caller).
    """
    secret = engine_secret()
    if not secret:
        raise RuntimeError("OT_ENGINE_INTERNAL_SECRET_FILE is not set: refusing to serve")
    executor = ThreadPoolExecutor(
        max_workers=DB_THREADS,
        thread_name_prefix="internal-rpc-db",
    )
    server = build_server(
        secret,
        LiveControlServicer(engine_name(), executor),
        MAX_CONCURRENT_RPCS,
    )
    server.add_insecure_port(f"0.0.0.0:{PORT}")
    await server.start()
    logger.info("internal-rpc listening on :%d", PORT)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await stop.wait()
    await server.stop(STOP_GRACE_S)
    executor.shutdown(wait=True, cancel_futures=True)
