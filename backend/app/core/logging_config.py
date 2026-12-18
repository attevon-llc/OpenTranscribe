"""Application logging configuration (text or structured JSON).

``configure_logging`` is the single entry point, called from ``app.main`` (web)
and ``@setup_logging.connect`` in ``app.core.celery`` (workers). It is
idempotent — safe to call more than once.

- ``LOG_FORMAT="text"`` (default): the human-readable format with the request id in
  square brackets (``-`` outside a request).
- ``LOG_FORMAT="json"``: ``pythonjsonlogger.json.JsonFormatter`` with
  ``asctime`` renamed to ``timestamp`` and ``levelname`` to ``level``; ``extra``
  fields (e.g. the access log's ``route``/``db_query_count``) are emitted as
  structured keys.
- In both modes a :class:`RequestIdFilter` injects ``request_id`` onto EVERY
  record (read from the audit ContextVar) so all lines — not just access
  logs — are correlatable across the HTTP→Celery boundary. With ``TRACING_ENABLED`` a
  :class:`TraceIdFilter` adds ``trace_id`` beside it (``-`` outside a span).
- :class:`PlaybackTokenPathFilter` sits on the ``uvicorn.access`` LOGGER, not the root
  handler: uvicorn logs requests through its own handler with ``propagate=False``, and a
  logger's filters run for every record logged to it whatever handler emits it (Python
  ``logging`` docs, "Filter Objects").
"""

import logging
import re

from app.core.config import settings
from app.core.request_context import get_request_id
from app.core.tracing import current_trace_id

#: Name of the root handler this module installs (``Handler.set_name``), so a test or a
#: later caller can tell it from a default handler another module added.
OBS_HANDLER_NAME = "opentranscribe.obs"

_JSON_FMT = "%(asctime)s %(levelname)s %(name)s %(message)s"
_TEXT_FMT = "%(asctime)s %(levelname)s:%(name)s:[%(request_id)s] %(message)s"

#: What the token segment of an HLS playback URL is logged as. nginx's ``ot_api`` log format
#: writes the same placeholder (``nginx/``, ``frontend/nginx*.conf``).
REDACTED_PATH_SEGMENT = "[redacted]"
#: The token segment of ``/api/files/{uuid}/hls/{token}/...`` (``services/playback/tokens.py``).
_HLS_TOKEN_SEGMENT = re.compile(r"(/files/[^/?#\s]+/hls/)[^/?#\s]+")
#: uvicorn's request logger (uvicorn ``config.LOGGING_CONFIG``).
UVICORN_ACCESS_LOGGER = "uvicorn.access"

_configured = False


class RequestIdFilter(logging.Filter):
    """Attach the current request id (or ``"-"``) to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Stamp the record with the current request id (``-`` outside a request)."""
        record.request_id = get_request_id() or "-"
        return True


class TraceIdFilter(logging.Filter):
    """Attach the current trace id (or ``"-"``) so logs and traces join."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Stamp the record with the active trace id (``-`` when tracing is off)."""
        record.trace_id = current_trace_id()
        return True


class ServiceTokenRedactionFilter(logging.Filter):
    """Mask the secret of any service token in a formatted log line (issue #1393).

    Defense in depth only: no code may log a token. The public id is kept, so the line still
    names which token was involved.
    """

    _TOKEN = re.compile(r"otst_([0-9a-f]{32})_[A-Za-z0-9_-]+")

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrite the record's message through the redaction filter."""
        message = record.getMessage()
        if "otst_" in message:
            masked = self._TOKEN.sub(r"otst_\1_[redacted]", message)
            if masked != message:
                record.msg = masked
                record.args = None
        return True


def redact_playback_token(text: str) -> str:
    """``text`` with the token segment of every HLS playback path replaced."""
    if "/hls/" not in text:
        return text
    return _HLS_TOKEN_SEGMENT.sub(rf"\g<1>{REDACTED_PATH_SEGMENT}", text)


class PlaybackTokenPathFilter(logging.Filter):
    """Replace the HLS playback token in a request path before the record is emitted.

    The token is a bearer credential until it expires (``MEDIA_URL_EXPIRE_SECONDS``), so it must
    not sit in a log anyone can read. uvicorn's access record carries the path as one of five
    positional ``args`` that its ``AccessFormatter`` unpacks, so each string argument is
    rewritten in place and the tuple keeps its shape.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrite the record's message and string arguments; never drop the record."""
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_playback_token(arg) if isinstance(arg, str) else arg for arg in record.args
            )
        if isinstance(record.msg, str):
            record.msg = redact_playback_token(record.msg)
        return True


def _install_access_log_filter() -> None:
    """Put one :class:`PlaybackTokenPathFilter` on ``uvicorn.access`` (idempotent)."""
    access = logging.getLogger(UVICORN_ACCESS_LOGGER)
    for existing in [f for f in access.filters if isinstance(f, PlaybackTokenPathFilter)]:
        access.removeFilter(existing)
    access.addFilter(PlaybackTokenPathFilter())


def _build_handler() -> logging.Handler:
    """Create the root stream handler with the format selected by settings."""
    handler = logging.StreamHandler()
    json_fmt, text_fmt = _JSON_FMT, _TEXT_FMT
    if settings.TRACING_ENABLED:
        json_fmt += " %(trace_id)s"
        text_fmt = text_fmt.replace("[%(request_id)s]", "[%(request_id)s %(trace_id)s]")
    if settings.LOG_FORMAT.lower() == "json":
        from pythonjsonlogger.json import JsonFormatter

        handler.setFormatter(
            JsonFormatter(
                json_fmt,
                rename_fields={"asctime": "timestamp", "levelname": "level"},
            )
        )
    else:
        handler.setFormatter(logging.Formatter(text_fmt))
    # Both branches: the text format references %(request_id)s, and the default
    # LOG_FORMAT is text, so a JSON-only filter left most deployments uncorrelated.
    handler.addFilter(RequestIdFilter())
    handler.addFilter(TraceIdFilter())
    handler.addFilter(ServiceTokenRedactionFilter())
    return handler


def configure_logging() -> None:
    """Configure the root logger handler/formatter (idempotent)."""
    global _configured

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # This function is the single authority for the root handler. Remove ALL
    # existing root handlers — ours from a prior call AND any default handler a
    # module-level ``logging.basicConfig`` installed during imports (imports run
    # before we are called, so a leftover default handler would double every
    # log line: one bare ``INFO:name:msg`` + one timestamped).
    for existing in list(root.handlers):
        root.removeHandler(existing)

    handler = _build_handler()
    handler.set_name(OBS_HANDLER_NAME)
    root.addHandler(handler)
    _install_access_log_filter()

    _configured = True
