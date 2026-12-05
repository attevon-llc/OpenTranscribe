"""Scopes a service token can carry (issue #1393).

The single source of the scope set: the ``service_token.scopes`` CHECK body, the admin API's
``Literal`` and the OpenAPI ``oauth2_scheme`` scope table are all built from it. Scope syntax
follows RFC 6749 section 3.3 (space-free tokens), as ``resource:action``.

Adding a scope is one constant here, one CHECK-widening migration and one row in
``tests/fixtures/service_token_routes.py``.
"""

from __future__ import annotations

from typing import Literal

SCOPE_MEDIA_SUBMIT = "media:submit"
SCOPE_MEDIA_READ = "media:read"
SCOPE_MEDIA_DELETE = "media:delete"

#: scope -> English description (shown in the OpenAPI document).
SERVICE_TOKEN_SCOPES: dict[str, str] = {
    SCOPE_MEDIA_SUBMIT: "Upload media files for transcription as the service account.",
    SCOPE_MEDIA_READ: "Read the service account's own files, captions and segments.",
    SCOPE_MEDIA_DELETE: "Move the service account's files to the trash and purge them.",
}


def service_token_scopes_check_sql() -> str:
    """Body of ``ck_service_token_scopes``: at least one scope, every one known."""
    values = ",".join(f"'{scope}'" for scope in SERVICE_TOKEN_SCOPES)
    return f"cardinality(scopes) >= 1 AND scopes <@ ARRAY[{values}]::text[]"


#: What an administrator sees for a token (``service_token_service.display_status``).
ServiceTokenStatus = Literal["active", "expiring_soon", "expired", "revoked", "rotated"]
