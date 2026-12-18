"""OpenTelemetry set-up: off unless ``TRACING_ENABLED``, then one trace across API, task and engine.

When the setting is off nothing here imports the SDK or an instrumentation package and no
provider exists; the module is a handful of early returns. When on, the SDK is built once per
process (``setup_tracing``), after any fork: the batch processor owns a thread, so a prefork
Celery child calls it from ``worker_process_init`` and a threads-pool worker from
``worker_init`` (``core/celery_worker_lifecycle.py``).

Spans come from the documented packages (FastAPI, Celery, SQLAlchemy, httpx). The engine's
gRPC calls get one hand-written CLIENT span each, and its W3C ``traceparent`` is injected into
the call metadata by ``engine_metadata`` (the gRPC package's interceptor wraps the call object
that ``EngineClient`` cancels). Redis is not instrumented. The provider is passed to every
instrumentor and never made the process-global one.

No attribute may hold a file name, an email, transcript text or a credential: URLs are
scrubbed of their query string by ``ScrubbingSpanProcessor`` before export (OpenTelemetry
Python docs, "Span processors"), and ids on engine spans are never user data.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING
from typing import Final

from app.core.config import settings

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SpanExporter
    from opentelemetry.trace import Span
    from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

#: Request paths that never produce a span (regex search, comma separated).
EXCLUDED_URLS: Final = "health,ready,metrics,/static/"
_ENGINE_TRACER: Final = "app.engine_client"

_provider: TracerProvider | None = None
_engines: list[Engine] = []
_instrumented_engines: list[Engine] = []


def tracing_enabled() -> bool:
    """Whether this process was asked to trace (``TRACING_ENABLED``)."""
    return bool(settings.TRACING_ENABLED)


def current_trace_id() -> str:
    """Hex trace id of the current span, ``-`` when tracing is off or no span is active."""
    if _provider is None:
        return "-"
    from opentelemetry import trace

    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else "-"


def setup_tracing(service_name: str, *, exporter: SpanExporter | None = None) -> bool:
    """Build the provider and start the instrumentors, once per process.

    Args:
        service_name: ``service.name`` when ``OTEL_SERVICE_NAME`` does not set one.
        exporter: Test seam: the exporter to use instead of OTLP over HTTP.

    Returns:
        Whether tracing is active. ``False`` (and nothing imported) when the setting is off.
    """
    global _provider
    if not tracing_enabled():
        return False
    if _provider is not None:
        return True

    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    from app.core.tracing_scrub import ScrubbingSpanProcessor

    resource = Resource.create()
    if str(resource.attributes.get("service.name", "")).startswith("unknown_service"):
        resource = resource.merge(Resource({"service.name": service_name}))
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(ScrubbingSpanProcessor())
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    _provider = provider

    from opentelemetry.instrumentation.celery import CeleryInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    CeleryInstrumentor().instrument(tracer_provider=provider)
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)
    for engine in _engines:
        _instrument_engine(engine)
    logger.info("Tracing on (service=%s)", resource.attributes.get("service.name"))
    return True


def register_engine(engine: Engine) -> None:
    """Trace this SQLAlchemy engine's statements once tracing is set up (now, if it is)."""
    _engines.append(engine)
    if _provider is not None:
        _instrument_engine(engine)


def _instrument_engine(engine: Engine) -> None:
    if engine in _instrumented_engines:
        return
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    SQLAlchemyInstrumentor().instrument(engine=engine, tracer_provider=_provider)
    _instrumented_engines.append(engine)


def get_provider() -> TracerProvider | None:
    """The provider ``setup_tracing`` built, ``None`` while tracing is off."""
    return _provider


def shutdown_tracing() -> None:
    """Flush and drop everything ``setup_tracing`` created (tests; a worker shutting down)."""
    global _provider
    if _provider is None:
        return
    from opentelemetry.instrumentation.celery import CeleryInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    CeleryInstrumentor().uninstrument()
    HTTPXClientInstrumentor().uninstrument()
    if _instrumented_engines:
        SQLAlchemyInstrumentor().uninstrument()
        _instrumented_engines.clear()
    _provider.shutdown()
    _provider = None


def start_engine_span(rpc: str, target: str) -> Span | None:
    """Open the CLIENT span of one engine call (``None`` when tracing is off)."""
    if _provider is None:
        return None
    from opentelemetry.trace import SpanKind

    return _provider.get_tracer(_ENGINE_TRACER).start_span(
        f"engine.{rpc}",
        kind=SpanKind.CLIENT,
        attributes={"rpc.system": "grpc", "rpc.method": rpc, "ot.engine.name": target},
    )


def end_engine_span(span: Span | None, error: BaseException | None = None) -> None:
    """Close an engine span, recording the gRPC status; the error text is never recorded."""
    if span is None:
        return
    from opentelemetry.trace import StatusCode

    code = getattr(error, "code", None)
    status = code() if callable(code) else None
    span.set_attribute("rpc.grpc.status_code", int(status.value[0]) if status else 0)
    if error is not None:
        span.set_status(StatusCode.ERROR)
    span.end()


@contextmanager
def engine_call(rpc: str, target: str) -> Iterator[Span | None]:
    """One CLIENT span around a unary engine call."""
    span = start_engine_span(rpc, target)
    try:
        yield span
    except BaseException as exc:
        end_engine_span(span, exc)
        raise
    end_engine_span(span)


def engine_metadata(span: Span | None) -> list[tuple[str, str]]:
    """The W3C trace context of ``span`` (or of the current span) as gRPC metadata pairs."""
    if _provider is None:
        return []
    from opentelemetry import propagate
    from opentelemetry import trace

    carrier: dict[str, str] = {}
    context = trace.set_span_in_context(span) if span is not None else None
    propagate.inject(carrier, context=context)
    return list(carrier.items())
