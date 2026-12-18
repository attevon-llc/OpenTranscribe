"""Span processor that strips URL query strings before any exporter sees a span.

Imports the OpenTelemetry SDK at module level, so ``app.core.tracing`` imports it only once
tracing is on.
"""

from opentelemetry.attributes import BoundedAttributes
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace import Span
from opentelemetry.sdk.trace import SpanProcessor

#: Span attributes that carry a URL or its query; the query string and fragment are cut.
URL_ATTRIBUTES = ("http.url", "url.full", "http.target", "url.path")
QUERY_ATTRIBUTES = ("url.query",)


class ScrubbingSpanProcessor(SpanProcessor):
    """Cut the query string from URL attributes as a span ends.

    A query string may carry a token, an email or a search phrase. It must be registered
    before the exporting processor: processors run in registration order, and ``on_end`` of a
    finished span edits the attribute mapping the exporters read.
    """

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        """Nothing to do at span start."""

    def on_end(self, span: ReadableSpan) -> None:
        """Replace the span's attribute mapping with a scrubbed copy when a URL needs cutting.

        A finished span's ``BoundedAttributes`` is immutable, so the mapping is swapped, not
        edited; every later processor and the exporter receive this same object.
        """
        attributes = dict(span.attributes or {})
        changed = False
        for key in URL_ATTRIBUTES:
            value = attributes.get(key)
            if isinstance(value, str) and ("?" in value or "#" in value):
                attributes[key] = value.split("?", 1)[0].split("#", 1)[0]
                changed = True
        for key in QUERY_ATTRIBUTES:
            if attributes.get(key):
                attributes[key] = ""
                changed = True
        if changed:
            span._attributes = BoundedAttributes(attributes=attributes, immutable=True)
