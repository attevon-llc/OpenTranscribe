"""Backend tracing (OBS-2): one trace across API, task and engine call; off means no SDK; no leaks.

Spans are captured with the SDK's in-memory exporter. The Celery leg runs a real worker thread on
the in-memory broker, so the context really travels in the task headers.
"""

from __future__ import annotations

import http.server
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from sqlalchemy import create_engine
from sqlalchemy import text

from app.core import tracing
from app.core.config import settings
from app.engine_client import client as engine_client
from app.engine_client._gen import engine_pb2 as pb
from app.middleware.tracing import instrument_app

SENTINELS = {
    "file name": "sentinel-file-name.wav",
    "email": "sentinel.user@example.invalid",
    "transcript": "sentinel transcript words",
    "token": "sentinel-token-0123",
}
BACKEND_DIR = Path(__file__).resolve().parents[3]


@pytest.fixture
def exporter(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    monkeypatch.setattr(settings, "TRACING_ENABLED", True)
    monkeypatch.setattr(tracing, "_engines", [])
    memory = InMemorySpanExporter()
    assert tracing.setup_tracing("test-service", exporter=memory)
    yield memory
    tracing.shutdown_tracing()


def _engine_call(seen: list[list[tuple[str, str]]]) -> None:
    """One ``EngineClient`` unary call against a fake stub method."""

    def fake(
        request: object, *, timeout: float, metadata: list[tuple[str, str]]
    ) -> pb.EmbedResponse:
        seen.append(metadata)
        return pb.EmbedResponse()

    client = engine_client.EngineClient("engine:1", headers=lambda: {"x-secret": "s"})
    client._unary(fake, pb.EmbedRequest(), 1.0)


def _all_attribute_text(spans: tuple) -> str:
    parts: list[str] = []
    for span in spans:
        parts += [str(v) for v in (span.attributes or {}).values()]
        parts.append(span.name)
        for event in span.events:
            parts += [str(v) for v in (event.attributes or {}).values()]
            parts.append(event.name)
        parts.append(str(span.status.description or ""))
    return "\n".join(parts)


def test_one_request_gives_api_task_and_engine_spans_with_one_trace_id(exporter: Any) -> None:
    from celery import Celery
    from celery.contrib.testing.worker import start_worker
    from opentelemetry.trace import SpanKind

    celery = Celery(
        "trace-test",
        broker="memory://",
        backend="cache+memory://",
    )
    metadata: list[list[tuple[str, str]]] = []

    @celery.task(name="trace_test.call_engine")
    def call_engine() -> str:
        _engine_call(metadata)
        return "done"

    app = FastAPI()
    results: list[Any] = []

    @app.get("/go")
    def go() -> dict[str, str]:
        # send_task: the suite's session fixture stubs Task.apply_async, not Celery.send_task
        results.append(celery.send_task(call_engine.name))
        return {"ok": "yes"}

    instrument_app(app)
    with start_worker(
        celery, perform_ctx=True, pool="solo", loglevel="WARNING", perform_ping_check=False
    ):
        assert TestClient(app).get("/go").status_code == 200
        assert results[0].get(timeout=20) == "done"

    spans = exporter.get_finished_spans()
    named = {(s.kind, s.name) for s in spans}
    assert named == {
        (SpanKind.SERVER, "GET /go"),
        (SpanKind.PRODUCER, "apply_async/trace_test.call_engine"),
        (SpanKind.CONSUMER, "run/trace_test.call_engine"),
        (SpanKind.CLIENT, "engine.Embed"),
    }
    assert len({s.context.trace_id for s in spans}) == 1
    traceparent = dict(metadata[0])["traceparent"]
    assert traceparent.split("-")[1] == format(spans[0].context.trace_id, "032x")


def test_with_tracing_off_no_sdk_object_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "TRACING_ENABLED", False)
    assert tracing.setup_tracing("x") is False
    assert tracing.start_engine_span("Embed", "t:1") is None
    assert tracing.engine_metadata(None) == []
    assert tracing.current_trace_id() == "-"
    assert tracing._provider is None
    assert type(trace.get_tracer_provider()).__module__.startswith("opentelemetry.trace")
    seen: list[list[tuple[str, str]]] = []
    _engine_call(seen)
    assert seen == [[("x-secret", "s")]]

    probe = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from app.core import tracing\n"
        "from app.engine_client import client\n"
        "assert tracing.setup_tracing('x') is False\n"
        "bad = [m for m in sys.modules if m.startswith(('opentelemetry.sdk.trace', "
        "'opentelemetry.instrumentation', 'opentelemetry.exporter'))]\n"
        "assert not bad, bad\n"
    )
    env = {**os.environ, "TRACING_ENABLED": "false"}
    done = subprocess.run(  # reason: fixed argv, the interpreter running this test
        [sys.executable, "-c", probe, str(BACKEND_DIR)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr


class _Echo(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # reason: the http.server hook name
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args: object) -> None:
        return


def test_no_sentinel_reaches_an_exported_attribute(exporter: Any) -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = FastAPI()
    db = create_engine("sqlite://")
    tracing.register_engine(db)

    @app.get("/search")
    def search(q: str, email: str, token: str) -> dict[str, str]:
        with db.connect() as conn:
            conn.execute(text("select :t"), {"t": SENTINELS["transcript"]})
        httpx.get(
            f"http://127.0.0.1:{server.server_port}/provider",
            params={"file": SENTINELS["file name"], "token": SENTINELS["token"]},
        )
        return {"q": q}

    instrument_app(app)
    query = {"q": SENTINELS["file name"], "email": SENTINELS["email"], "token": SENTINELS["token"]}
    response = TestClient(app).post("/search", json={"text": SENTINELS["transcript"]})
    assert response.status_code == 405
    assert TestClient(app).get("/search", params=query).status_code == 200
    server.shutdown()

    spans = exporter.get_finished_spans()
    kinds = {s.name.split(" ")[0] for s in spans}
    assert {"GET", "select"} <= kinds, kinds
    exported = _all_attribute_text(spans)
    assert any("/provider" in str(s.attributes.get("http.url", "")) for s in spans)
    for label, value in SENTINELS.items():
        assert value not in exported, f"{label} leaked into a span attribute"


@pytest.mark.parametrize(
    ("pool", "sets_up"), [("threads", True), ("solo", True), ("prefork", False)]
)
def test_only_pools_that_never_fork_set_up_in_worker_init(
    monkeypatch: pytest.MonkeyPatch, pool: str, sets_up: bool
) -> None:
    from types import SimpleNamespace

    from app.core import celery_worker_lifecycle

    calls: list[str] = []
    monkeypatch.setattr(celery_worker_lifecycle, "setup_tracing", calls.append)
    celery_worker_lifecycle.init_pool_tracing(sender=SimpleNamespace(pool_cls=pool))
    assert bool(calls) is sets_up


def test_log_records_carry_the_trace_id(exporter: Any) -> None:
    import logging

    from app.core.logging_config import TraceIdFilter

    record = logging.LogRecord("n", logging.INFO, __file__, 1, "m", None, None)
    TraceIdFilter().filter(record)
    assert record.__dict__["trace_id"] == "-"
    provider = tracing._provider
    assert provider is not None
    with provider.get_tracer("t").start_as_current_span("s") as span:
        TraceIdFilter().filter(record)
        assert record.__dict__["trace_id"] == format(span.get_span_context().trace_id, "032x")
