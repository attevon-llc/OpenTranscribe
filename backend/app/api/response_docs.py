"""OpenAPI ``responses=`` fragments for endpoints whose body is not a Pydantic model.

A route that streams a file, an event stream, an XML document or a redirect cannot name a
``response_model``, yet an operation with no declared body type leaves the generated contract
(and the frontend types built from it) silent about what the call returns. Pair each fragment
with ``response_class=Response`` on the decorator so FastAPI does not add its default empty
JSON body, and the media type named here is the only one the contract advertises.

FastAPI docs: https://fastapi.tiangolo.com/advanced/additional-responses/
"""

from __future__ import annotations

from typing import Any

_TEXT: dict[str, Any] = {"type": "string"}
_BINARY: dict[str, Any] = {"type": "string", "format": "binary"}
_EMPTY_BODY: dict[str, Any] = {"type": "string", "maxLength": 0}

TEXT_MEDIA_TYPES = frozenset(
    {
        "text/csv",
        "text/plain",
        "text/vtt",
        "text/markdown",
        "text/event-stream",
        "application/xml",
        "application/x-subrip",
        "application/vnd.apple.mpegurl",
    }
)


def body_response(
    description: str, *media_types: str, status_code: int = 200
) -> dict[int | str, dict[str, Any]]:
    """A ``responses=`` entry for ``status_code`` with a text or binary body per media type."""
    content = {
        media_type: {"schema": _TEXT if media_type in TEXT_MEDIA_TYPES else _BINARY}
        for media_type in media_types
    }
    return {status_code: {"description": description, "content": content}}


def empty_body_response(description: str) -> dict[int | str, dict[str, Any]]:
    """A 200 whose body is empty and whose status is the whole answer."""
    return {200: {"description": description, "content": {"text/plain": {"schema": _EMPTY_BODY}}}}


def event_stream_response(description: str) -> dict[int | str, dict[str, Any]]:
    """A 200 Server-Sent Events stream."""
    return body_response(description, "text/event-stream")


def json_download_response(description: str, *text_types: str) -> dict[int | str, dict[str, Any]]:
    """A download offered as JSON (an array of objects) or as the given text media types."""
    entry = body_response(description, *text_types)
    entry[200]["content"]["application/json"] = {
        "schema": {"type": "array", "items": {"type": "object", "additionalProperties": True}}
    }
    return entry
