"""The FastAPI server span (OpenTelemetry), added once the SDK is set up (``core/tracing.py``)."""

from fastapi import FastAPI

from app.core.tracing import EXCLUDED_URLS
from app.core.tracing import get_provider


def instrument_app(app: FastAPI) -> None:
    """Add the server-span middleware to ``app`` (call after the last ``add_middleware``).

    A no-op while tracing is off. The send/receive internal spans are dropped: one span per
    ASGI message is volume without a question it answers.
    """
    provider = get_provider()
    if provider is None:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls=EXCLUDED_URLS,
        exclude_spans=["receive", "send"],
    )
