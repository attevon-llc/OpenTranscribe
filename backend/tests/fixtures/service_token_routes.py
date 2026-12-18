"""Every route a service token can reach, and the scope it needs (issue #1393).

The reviewable list: opening a route to service tokens means declaring
``Security(..., scopes=[...])`` on every auth path of the route AND adding one row here.
``tests/unit/auth/test_service_token_scope_declarations.py`` fails when the two disagree, and the
wave's route sweep (``tests/api/test_service_token_route_sweep.py``) drives every route.

Keys are ``"METHOD /api/path"`` (the route template), values the single scope required.
"""

from __future__ import annotations

SERVICE_TOKEN_ROUTES: dict[str, str] = {
    # Submit: prepare the record, then upload the bytes (X-File-ID, X-Skip-Summary).
    "POST /api/files/prepare": "media:submit",
    "POST /api/files": "media:submit",
    # Read: poll the file, then fetch captions and segments.
    "GET /api/files/{file_uuid}": "media:read",
    "GET /api/files/{file_uuid}/captions": "media:read",
    "GET /api/files/{file_uuid}/segments": "media:read",
    "GET /api/files/{file_uuid}/speaker-timeline": "media:read",
    # Delete: move to the trash, then purge (two calls; see the docs page).
    "DELETE /api/files/{file_uuid}": "media:delete",
    "DELETE /api/files/{file_uuid}/purge": "media:delete",
}
