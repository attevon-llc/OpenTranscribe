"""Every 2xx response in the OpenAPI contract names a body type (pure, no database).

An operation whose JSON 2xx schema is ``{}`` (or that declares no body at all, apart from 204)
tells the generated frontend types and every API client nothing about what the call returns.
Read from the app's own OpenAPI document, so a new route that returns a bare ``JSONResponse`` or
a ``dict`` with no ``response_model`` fails here without a stack.

A route whose body is a file, an event stream or XML declares that media type through
``app.api.response_docs``; a JSON one names a Pydantic model.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import APIRouter
from fastapi import FastAPI

from app.api.response_docs import body_response
from app.main import app

pytestmark = pytest.mark.unit

HTTP_METHODS = ("get", "post", "put", "patch", "delete")
#: No body is the whole answer for these.
BODYLESS_STATUSES = {"204", "205"}


def untyped_success_bodies(spec: dict[str, Any]) -> list[str]:
    """``"METHOD /path STATUS reason"`` for every 2xx that leaves its body type undeclared."""
    offenders: list[str] = []
    for path, operations in spec["paths"].items():
        for method in HTTP_METHODS:
            operation = operations.get(method)
            if operation is None:
                continue
            for status, response in operation["responses"].items():
                if not status.startswith("2") or status in BODYLESS_STATUSES:
                    continue
                content = response.get("content")
                label = f"{method.upper()} {path} {status}"
                if not content:
                    offenders.append(f"{label} declares no body")
                    continue
                for media_type, media in content.items():
                    if media.get("schema", {}) == {}:
                        offenders.append(f"{label} {media_type} has an empty schema")
    return offenders


def test_every_2xx_response_names_a_body_type():
    assert untyped_success_bodies(app.openapi()) == []


def test_the_check_flags_an_untyped_route_and_accepts_a_declared_one():
    probe = FastAPI()
    router = APIRouter()

    @router.get("/untyped")
    def untyped():
        return {"anything": 1}

    @router.get("/bodyless", status_code=204)
    def bodyless():
        return None

    from fastapi import Response

    @router.get(
        "/download",
        response_class=Response,
        responses=body_response("a csv", "text/csv"),
    )
    def download():
        return Response(content="a,b", media_type="text/csv")

    probe.include_router(router)

    assert untyped_success_bodies(probe.openapi()) == [
        "GET /untyped 200 application/json has an empty schema"
    ]


@pytest.mark.parametrize(
    ("method", "path", "media_types"),
    [
        ("get", "/api/admin/audit-logs/export", {"text/csv", "application/json"}),
        ("get", "/api/org-admin/audit-logs/export", {"text/csv", "application/json"}),
        ("get", "/api/admin/takedown-notices/export", {"text/csv", "application/json"}),
        ("get", "/api/files/{file_uuid}/captions", {"text/vtt"}),
        ("get", "/api/files/{file_uuid}/summary/export", {"text/markdown"}),
        ("get", "/api/files/{file_uuid}/hls/{token}/main.m3u8", {"application/vnd.apple.mpegurl"}),
        ("get", "/api/files/{file_uuid}/download-stream", {"text/event-stream"}),
        ("get", "/api/files/bulk-export-stream", {"text/event-stream"}),
        ("post", "/api/chat/conversations/{conversation_uuid}/messages", {"text/event-stream"}),
        ("get", "/api/auth/saml/metadata", {"application/xml"}),
        ("get", "/scim/v2/Users", {"application/scim+json"}),
        ("post", "/scim/v2/Groups", {"application/scim+json"}),
    ],
)
def test_non_json_bodies_advertise_the_media_type_the_handler_sends(method, path, media_types):
    responses = app.openapi()["paths"][path][method]["responses"]
    declared = next(r for s, r in responses.items() if s.startswith("2"))
    assert set(declared["content"]) == media_types
