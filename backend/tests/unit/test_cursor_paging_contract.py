"""The user-facing lists page by keyset cursor, never by page number or offset (pure, no database).

Read from the app's own OpenAPI document, so a route that grows a ``page``/``offset``/``skip``
parameter back, or drops ``next_cursor`` from its response, fails here without a stack. OFFSET
paging repeats or skips rows when the list changes between two requests; the DB-backed proof of
that is each family's ``*_keyset_paging`` test.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from starlette.requests import Request

from app.db.keyset import InvalidCursorError
from app.main import app
from app.main import handle_invalid_cursor

pytestmark = pytest.mark.unit

OFFSET_PARAMS = {"page", "page_size", "offset", "skip", "per_page", "segment_offset"}

#: (path, the cursor parameter, the response field that carries the next cursor).
CURSOR_ROUTES: list[tuple[str, str, str]] = [
    ("/api/files/trash", "cursor", "next_cursor"),
]


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    document: dict[str, Any] = app.openapi()
    return document


def _get(spec: dict[str, Any], path: str) -> dict[str, Any]:
    assert path in spec["paths"], f"{path} is not a route"
    operation: dict[str, Any] = spec["paths"][path]["get"]
    return operation


def _response_fields(spec: dict[str, Any], operation: dict[str, Any]) -> set[str]:
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    ref = schema.get("$ref") or schema.get("items", {}).get("$ref")
    assert ref, f"200 has no named schema: {schema}"
    return set(spec["components"]["schemas"][ref.rsplit("/", 1)[1]]["properties"])


@pytest.mark.parametrize(("path", "cursor", "field"), CURSOR_ROUTES, ids=lambda v: str(v))
def test_the_list_takes_a_cursor_and_no_page_number(spec, path, cursor, field):
    operation = _get(spec, path)
    params = {p["name"] for p in operation.get("parameters", [])}
    assert cursor in params
    assert "limit" in params or cursor != "cursor"
    assert not params & OFFSET_PARAMS, f"{path} still pages by {params & OFFSET_PARAMS}"
    assert field in _response_fields(spec, operation)


def test_a_cursor_the_server_did_not_mint_is_a_422_with_a_stable_code():
    assert app.exception_handlers[InvalidCursorError] is handle_invalid_cursor
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    response = asyncio.run(handle_invalid_cursor(request, InvalidCursorError("invalid cursor")))
    assert response.status_code == 422
    assert json.loads(bytes(response.body)) == {"detail": {"code": "invalid_cursor"}}
