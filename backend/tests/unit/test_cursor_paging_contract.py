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

#: ``per_page`` alone is a page size (the speaker-cluster routes kept the name); with ``page``
#: it was page-number paging, which ``page`` itself already catches.
OFFSET_PARAMS = {"page", "page_size", "offset", "skip", "per_page", "segment_offset"}

#: (path, the cursor parameter, the response field that carries the next cursor; ``None``
#: for a route whose 200 is untyped or whose cursor travels in a header).
CURSOR_ROUTES: list[tuple[str, str, str | None]] = [
    ("/api/files", "cursor", "next_cursor"),
    ("/api/files/trash", "cursor", "next_cursor"),
    ("/api/files/{file_uuid}/segments", "segment_cursor", "next_segment_cursor"),
    ("/api/collections", "cursor", "next_cursor"),
    ("/api/collections/{collection_uuid}/media", "cursor", "next_cursor"),
    ("/api/collections/{collection_uuid}/shares", "cursor", "next_cursor"),
    ("/api/chat/conversations", "cursor", "next_cursor"),
    ("/api/chat/conversations/{conversation_uuid}/messages", "cursor", "next_cursor"),
    ("/api/speakers", "cursor", None),
    ("/api/speaker-clusters", "cursor", None),
    ("/api/speaker-clusters/unverified/inbox", "cursor", None),
    ("/api/tasks", "cursor", "next_cursor"),
    ("/api/prompts", "cursor", "next_cursor"),
    ("/api/prompts/shared/library", "cursor", "next_cursor"),
    ("/api/watch-sources/{source_uuid}/files", "cursor", "next_cursor"),
    ("/api/admin/files/quarantined", "cursor", "next_cursor"),
    ("/api/org-admin/files/quarantined", "cursor", "next_cursor"),
    ("/api/admin/holds", "cursor", "next_cursor"),
    ("/api/org-admin/holds", "cursor", "next_cursor"),
    ("/api/admin/holds/files/search", "cursor", "next_cursor"),
    ("/api/org-admin/holds/files/search", "cursor", "next_cursor"),
    ("/api/support-access/grants", "cursor", "next_cursor"),
    ("/api/support-access/grants/{grant_uuid}/uses", "cursor", "next_cursor"),
    ("/api/org-admin/support-access", "cursor", "next_cursor"),
    ("/api/org-admin/support-access/{grant_uuid}/uses", "cursor", "next_cursor"),
    ("/api/users/me/support-access", "cursor", "next_cursor"),
    ("/api/users/me/support-access/{grant_uuid}/uses", "cursor", "next_cursor"),
    ("/api/admin/takedown-notices", "cursor", "next_cursor"),
    ("/api/takedown-notices/mine", "cursor", "next_cursor"),
    ("/api/users", "cursor", "next_cursor"),
    ("/api/admin/users", "cursor", "next_cursor"),
    ("/api/admin/users/search", "cursor", None),
    ("/api/admin/user-approvals", "cursor", "next_cursor"),
    ("/api/admin/auth-config/audit/{category}", "cursor", "next_cursor"),
    ("/api/admin/gdpr/erasures", "cursor", "next_cursor"),
    ("/api/legal/acknowledgments", "cursor", "next_cursor"),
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
    assert any(p.endswith("limit") or p == "per_page" for p in params), f"{path}: no page size"
    assert not params & OFFSET_PARAMS - {"per_page"}, f"{path} still pages by offset"
    if field is not None:
        assert field in _response_fields(spec, operation)


def test_the_file_detail_hands_out_the_next_segment_cursor_and_takes_no_offset(spec):
    operation = _get(spec, "/api/files/{file_uuid}")
    params = {p["name"] for p in operation.get("parameters", [])}
    assert "segment_offset" not in params
    assert "next_segment_cursor" in _response_fields(spec, operation)


def test_the_full_speaker_list_documents_its_cursor_header(spec):
    headers = _get(spec, "/api/speakers")["responses"]["200"].get("headers", {})
    assert "X-Next-Cursor" in headers


def test_a_cursor_the_server_did_not_mint_is_a_422_with_a_stable_code():
    assert app.exception_handlers[InvalidCursorError] is handle_invalid_cursor
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
    response = asyncio.run(handle_invalid_cursor(request, InvalidCursorError("invalid cursor")))
    assert response.status_code == 422
    assert json.loads(bytes(response.body)) == {"detail": {"code": "invalid_cursor"}}
