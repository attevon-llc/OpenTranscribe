"""Every mounted backend route must have a caller.

The dead-surface shape this closes: five endpoints and a service layer, shipped
green, with no UI ever calling them — group mappings, before its admin panel
existed. A route with storage, validation, and a passing API test can still be
completely unreachable by any human using the product.

A route counts as having a caller when at least one of these holds:

1. **A frontend call site.** ``axiosInstance.<method>(...)`` (relative to the
   ``/api`` baseURL) or ``fetch``/``EventSource``/``WebSocket`` with the full path,
   anywhere under ``frontend/src``.
2. **A documented external-integration contract.** SCIM (RFC 7644, consumed by an
   IdP's provisioning connector), OIDC/SAML/PKI/proxy authentication flows
   (consumed by an identity provider or an authenticating reverse proxy, never by
   this app's own frontend), and infrastructure probes (health/metrics/docs).
3. **An explicit allow-list entry with a reason** — ``NO_FRONTEND_CALLER``,
   mirroring ``KNOWN_PUBLIC`` in ``test_route_privilege_tiers.py``.

Why AST/regex and not "the endpoint has a test"
------------------------------------------------
A passing API test proves the *backend* behaves correctly when called — it says
nothing about whether the *product* ever calls it. That is precisely the gap that
let group mappings ship reachable only from a Python test file.

Path matching
-------------
Backend paths use FastAPI's ``{param}`` placeholders; the frontend either embeds
``${expr}`` template interpolation or builds the path with a helper. Both sides are
normalized to a wildcard token and compared by segment count, so ``/files/{uuid}``
matches a frontend call to `` `/files/${fileId}` `` without needing to know the
frontend's variable name.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[3]
_REPO_ROOT = _BACKEND_ROOT.parent
_FRONTEND_SRC = _REPO_ROOT / "frontend" / "src"

#: A single token standing in for any dynamic path segment, on either side.
_WILDCARD = "*"

#: Route path prefixes that are documented external-integration contracts, not
#: reachable from (or meant to be reached by) this app's own frontend. Each is a
#: real caller — an IdP, a provisioning connector, an authenticating proxy, or an
#: infrastructure probe — just not one this scanner can see in `frontend/src`.
_EXTERNAL_INTEGRATION_PREFIXES = (
    "/scim/v2",  # RFC 7644 — an IdP's SCIM connector
    "/api/auth/oidc",  # an OIDC identity provider's redirect/callback
    "/api/auth/saml",  # a SAML identity provider's POST/redirect targets
    "/api/auth/pki",  # mTLS-terminating proxy or the browser's client-cert prompt
    "/api/auth/proxy",  # an authenticating reverse proxy asserting a header
    "/health",
    "/metrics",
    # Build identity. Mostly the same category as /health — the release harness
    # (which asserts the running version equals the version under test),
    # `opentranscribe.sh version`, and anything checking what is deployed. Since
    # issue #862 `AboutModal.svelte` calls it too (it needs `git_sha` for the AGPL
    # §13 source offer), so this entry is no longer load-bearing for that route;
    # it stays because those non-SPA callers are still the majority of them.
    "/api/version",
    "/api/docs",
    "/api/redoc",
    "/api/openapi",
)

#: Routes with no frontend call site, each with a reviewed reason. Mirrors
#: ``KNOWN_PUBLIC`` in ``test_route_privilege_tiers.py`` — an entry here is a
#: decision, not an omission, and must name who the real caller is.
NO_FRONTEND_CALLER: dict[str, str] = {
    # The WebSocket handshake path itself — matched via `new WebSocket(...)`,
    # whose URL this scanner does not parse the same way as an HTTP call.
    # The file's thumbnail: the URL is server-provided (`thumbnail_url` on every file response and
    # websocket event, services/notifications and files/detail_response.py) and fetched from that
    # field, so no call site spells the path.
    "/api/files/{file_uuid}/thumbnail": "Real caller: frontend/src/lib/gallery/thumbnailCache.ts, fetching the server-provided thumbnail_url",
    # Operator API of the documented chunk-index rebuild and neural-model deploy; the admin panel
    # for them waits on the owner's UX audit (#125). Documented in docs-site/docs/operations/embedding-spaces.md
    # and configuration/neural-search-hybrid.md.
    "/api/search/rebuild": "Operator API: POST starts a whole-deployment rebuild with another model (documented in embedding-spaces.md and neural-search-setup.md), GET reports its status",
    "/api/search/rebuild/cancel": "Operator API: stops a documented POST /api/search/rebuild while it is still building",
    "/api/search/rebuild/finish": "Operator API: ends the rollback window of a documented rebuild now, deleting the previous index",
    "/api/search/rebuild/rollback": "Operator API: swaps back to the index a documented rebuild replaced, inside the rollback window",
    "/api/search/models/neural/{model_name:path}/deploy": (
        "B: operator or integration API of this build, neural model deployment, documented in neural-search-hybrid.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/search/models/neural/{model_name:path}/undeploy": (
        "B: operator or integration API of this build, neural model undeploy, the counterpart of the documented deploy route; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/ws": "Real caller: frontend/src/stores/websocket/websocket.ts (WebSocket, not axios/fetch)",
    # HLS playback: server-provided URLs, never path literals in frontend/src. The playlist URL
    # is minted by services/playback/session_service._url and returned in the `url` field of
    # /stream-url and /playback-session; init.mp4 and seg/<n>.m4s are relative URIs inside that
    # playlist (engine/crates/ot-engine-playback/src/playlist.rs), so the media stack resolves
    # them against the playlist URL. No call site exists to scan, by design.
    "/api/files/{file_uuid}/hls/{token}/main.m3u8": "Real caller: frontend/src/lib/player/hlsSource.ts (hls.loadSource(url), or media.src = url for native HLS) with the url /stream-url or /playback-session returned",
    "/api/files/{file_uuid}/hls/{token}/init.mp4": "Real caller: hls.js or native HLS, resolving the playlist's EXT-X-MAP URI (playlist.rs INIT_URI) against the main.m3u8 URL",
    "/api/files/{file_uuid}/hls/{token}/seg/{number}.m4s": "Real caller: hls.js or native HLS, resolving the playlist's segment URIs (seg/<n>.m4s, playlist.rs) against the main.m3u8 URL",
    "/api/files/{file_uuid}/hls/{token}/release": "Real caller: frontend/src/lib/player/hlsRelease.ts (sendBeacon / keepalive fetch of the session URL with main.m3u8 replaced by release, which the scan cannot see)",
    # /token is FastAPI's OAuth2PasswordBearer-conventional path (what Swagger's
    # "Authorize" button and any OAuth2-tooling client posts to); /login is the
    # same handler registered a second time "for frontend compatibility"
    # (backend/app/api/endpoints/auth/login.py, the two @router.post decorators
    # stacked on login_for_access_token) and is what the SPA actually calls.
    "/api/auth/token": "Real caller: OAuth2PasswordBearer/Swagger tooling, not the SPA — /login is the frontend alias of the same handler",
    # nginx's own `auth_request /api/auth/flower-authz;` subrequest (see the
    # module docstring in app/api/endpoints/auth/flower.py) — never fetched by
    # the SPA, which never talks to Flower at all.
    "/api/auth/flower-authz": "Real caller: nginx auth_request subrequest gating /flower/ (app/api/endpoints/auth/flower.py)",
    # Both routed through streamPost() (frontend/src/lib/api/chatStream.ts), a
    # shared SSE-streaming helper — the path is a function ARGUMENT there, not
    # a literal at a fetch()/EventSource() call site, so this scanner's regex
    # (which only resolves inline literals and local-const template slots)
    # cannot see it. Confirmed real by direct inspection of chatStream.ts.
    "/api/chat/conversations/{conversation_uuid}/regenerate": "Real caller: frontend/src/lib/api/chatStream.ts:streamRegenerate, via the streamPost() helper",
    "/api/chat/conversations/{conversation_uuid}/messages/{message_uuid}/edit": "Real caller: frontend/src/lib/api/chatStream.ts:streamEditMessage, via the streamPost() helper",
    # The SPA stopped calling this in #1046: chat's context window now comes from
    # /api/llm/status, which works when the llm-settings router is not mounted.
    # The route still answers "which configuration is the user's active one",
    # and the E2E suites read it for exactly that before pinning a model.
    # v456 (#1357). A health probe for the unique-object-key indexes, read by the operator while
    # running the split tool; nothing in the SPA shows it on purpose (counts only, no remedy to
    # click) -- docs-site/docs/operations/object-storage.md names the route.
    "/api/admin/privacy-policy/purge-reverify": "API-only operator command (#1334): runs the scheduled privacy.purge_reverify now; documented in docs-site/docs/operations/upgrading-to-0-7-0.md, pinned by api/privacy_purge/test_privacy_purge_reverify_command.py",
    "/api/admin/files/{file_uuid}/remove": "API-only legal-takedown command (#1213 phase C): irreversible destruction of a file whose takedown was upheld, driven through the API by the operator on purpose (no button, so a mis-click cannot destroy evidence); documented in docs-site/docs/compliance/audit-log.md and docs/security/abuse-and-takedown.md",
    "/api/admin/data-integrity/storage/keys": "API-only: operator probe paired with `python -m app.scripts.split_shared_storage_paths`; documented as an API read in docs-site/docs/operations/object-storage.md",
    # v400 (#362 lane C5). CommentSection.svelte serves BOTH planes from one
    # --- Verdicts of the 36 former _NOT_YET_VERIFIED routes (class A is the CSV export, seen by the
    # scanner below). B: kept operator API, M: organizations only, C: dead, deleted by a later lane. ---
    "/api/admin/gdpr/erase-user/{user_uuid}": (
        "B: operator or integration API of this build, GDPR erasure driven by curl (decision 10 of issue #1353, AdminApi must not name erase methods); documented in docs-site/docs/configuration/api-operator-routes.md (section erasure-and-receipts)"
    ),
    "/api/admin/gdpr/erase-file/{file_uuid}": (
        "B: operator or integration API of this build, GDPR file erasure driven by curl; documented in docs-site/docs/configuration/api-operator-routes.md (section erasure-and-receipts)"
    ),
    "/api/admin/gdpr/erasures": (
        "B: operator or integration API of this build, lists the erasure ledger; documented in docs-site/docs/configuration/api-operator-routes.md (section erasure-and-receipts)"
    ),
    "/api/admin/gdpr/erasures/{ledger_uuid}/receipts": (
        "B: operator or integration API of this build, erasure receipts, API-only on purpose; documented in docs-site/docs/configuration/api-operator-routes.md (section erasure-and-receipts)"
    ),
    "/api/admin/gdpr/erasure-receipt/ignored-indices": (
        "B: operator or integration API of this build, receipt probe setting, documented in docs-site/docs/operations/gdpr-erasure.md; documented in docs-site/docs/configuration/api-operator-routes.md (section erasure-and-receipts)"
    ),
    "/api/admin/engine-settings/metrics": (
        "B: operator or integration API of this build, engine metrics read, named in docs-site/docs/operations/upgrading-to-0-7-0-api.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/admin/media-duration-backfill": (
        "B: operator or integration API of this build, one-time maintenance trigger, documented in docs-site/docs/operations/storage-recovery.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/admin/timing": (
        "B: operator or integration API of this build, pipeline timing read, documented in docs-site/docs/developer-guide/pipeline-timing.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/admin/timing/{task_id}": (
        "B: operator or integration API of this build, per-task pipeline timing read, documented in docs-site/docs/developer-guide/pipeline-timing.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/admin/timing-summary/recent": (
        "B: operator or integration API of this build, recent timing summary, documented in docs-site/docs/developer-guide/pipeline-timing.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/search/repair-indices": (
        "B: operator or integration API of this build, search index repair trigger, documented in docs-site/docs/operations/restore.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/search/models/neural/{model_name:path}/register": (
        "B: operator or integration API of this build, neural model registration, documented in docs-site/docs/configuration/neural-search-hybrid.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/files/management/stuck": (
        "B: operator or integration API of this build, stuck-file listing for cron jobs, documented in docs-site/docs/operations/runbooks-processing.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/files/management/cleanup-orphaned": (
        "B: operator or integration API of this build, stuck-file recovery for cron jobs, documented in docs-site/docs/operations/runbooks-processing.md; documented in docs-site/docs/configuration/api-operator-routes.md (section maintenance-and-timing)"
    ),
    "/api/tasks/{task_id}": (
        "B: operator or integration API of this build, per-task status for scripts that poll a task; documented in docs-site/docs/configuration/api-operator-routes.md (section task-file-and-account-operations)"
    ),
    "/api/admin/users/{user_uuid}": (
        "B: operator or integration API of this build, account deletion by an administrator, documented in docs-site/docs/operations/upgrading-to-0-7-0-api.md; documented in docs-site/docs/configuration/api-operator-routes.md (section task-file-and-account-operations)"
    ),
    "/api/files/batch-extract": (
        "B: operator or integration API of this build, bulk topic extraction, documented in docs-site/docs/operations/upgrading-to-0-7-0-api.md; documented in docs-site/docs/configuration/api-operator-routes.md (section task-file-and-account-operations)"
    ),
    "/api/files/{file_uuid}/force": (
        "B: operator or integration API of this build, administrator force delete, documented in docs-site/docs/operations/upgrading-to-0-7-0-api.md; documented in docs-site/docs/configuration/api-operator-routes.md (section task-file-and-account-operations)"
    ),
    "/api/files/{file_uuid}/recover": (
        "B: operator or integration API of this build, file recovery, documented in docs-site/docs/operations/upgrading-to-0-7-0-api.md; documented in docs-site/docs/configuration/api-operator-routes.md (section task-file-and-account-operations)"
    ),
    "/api/usage/me/daily": (
        "B: operator or integration API of this build, daily usage series, documented in docs-site/docs/features/usage-tracking.md; documented in docs-site/docs/configuration/api-operator-routes.md (section usage)"
    ),
    "/api/support-access/grants/{grant_uuid}/uses": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/support-access": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/support-access/{grant_uuid}/uses": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/support-access/{grant_uuid}/approve": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/support-access/{grant_uuid}/deny": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/users/me/support-access": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/users/me/support-access/{grant_uuid}/uses": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/users/me/support-access/{grant_uuid}/approve": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/users/me/support-access/{grant_uuid}/deny": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/gdpr/erase-organization": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/gdpr/erase-user/{user_uuid}": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/gdpr/erase-file/{file_uuid}": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/gdpr/erasures/{ledger_uuid}/receipts": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
    "/api/org-admin/ownership/transfer": (
        "M: served only where the organizations capability is on; 404 in this build (listed in docs-site/docs/configuration/api-operator-routes.md, section Not served by this build)"
    ),
}


def _normalize_backend_path(path: str) -> tuple[str, ...]:
    """FastAPI `{param}` segments -> wildcard; split into segments."""
    segments = [seg for seg in path.split("/") if seg]
    return tuple(
        _WILDCARD if seg.startswith("{") and seg.endswith("}") else seg for seg in segments
    )


#: `axiosInstance.get('/path', ...)` / `.post(\`/path/${x}\`, ...)` — the path
#: argument is the first positional arg, single- or double-quoted or a backtick
#: template literal, OR a bare identifier (`const endpoint = \`/x/${id}\`; ...
#: axiosInstance.get(endpoint)`) — group 2 catches that case, resolved the same
#: way as a `${NAME}` slot. `<Type>` is an optional TypeScript generic argument
#: between the method name and the call's opening paren
#: (`axiosInstance.get<Resp>('/x')`) — matched non-greedily against *any*
#: character (`[\s\S]*?`, not `[^>(]*`) so a generic that itself nests angle
#: brackets (`axiosInstance.get<Array<{ ... }>>(...)`) or spans multiple lines
#: still resolves: `[^>(]*` stopped at the first inner `>`, which made every
#: multi-line/nested-generic call invisible to the scanner. Whitespace is allowed
#: before the `.` for the same reason: prettier breaks a promise chain as
#: `axiosInstance\n  .get('/x')\n  .then(...)`, which a bare `\.` never matched.
# `client` is the AxiosInstance that components/comments/commentRequests.ts receives as a
# parameter, so its calls are real calls to the same /api routes.
_AXIOS_CALL_RE = re.compile(
    r"(?:axiosInstance|client)\s*\.(?:get|post|put|patch|delete)(?:<[\s\S]*?>)?\("
    r"\s*(?:[`'\"]([^`'\"]*)[`'\"]|(\w+))"
)

#: `fetch('/api/path')` / `new EventSource(\`/api/path/${x}\`)` — full path, already
#: `/api`-prefixed, unlike the axios form.
_ABSOLUTE_CALL_RE = re.compile(r"(?:\bfetch|new EventSource)\(\s*[`'\"](/api/[^`'\"]*)[`'\"]")

#: A CSV export linked rather than fetched: a full ``/api/...csv`` path in a string
#: (``window.location.assign(UPGRADE_EXPORT_URLS[kind])`` or an ``href``), which the browser
#: downloads with the session cookie. No axios call spells it, so the call scan above never sees it.
_CSV_LINK_RE = re.compile(r"[`'\"](/api/[^`'\"?]*\.csv)(?:\?[^`'\"]*)?[`'\"]")

#: `${expr}` template interpolation, or a `+ variable +` string-concat segment —
#: either becomes a wildcard segment, same as a FastAPI `{param}`.
_TEMPLATE_EXPR_RE = re.compile(r"\$\{([^}]*)\}")

#: `const BASE = '/watch-sources';` or a TS class field
#: (`private static readonly BASE_PATH = '/asr-settings';`, with an optional type
#: annotation) — a path-prefix constant. Several API modules build every call as
#: `` `${BASE}/suffix` `` or `` `${this.BASE_PATH}/suffix` ``, so resolving these
#: is what tells that apart from a per-request dynamic segment (a uuid, an id) —
#: the latter has no such binding and stays a wildcard.
_LOCAL_CONST_RE = re.compile(
    r"^\s*(?:private\s+|public\s+|protected\s+|static\s+|readonly\s+|const\s+)*"
    r"(\w+)\s*(?::\s*[\w<>\[\], ]+\s*)?=\s*[`'\"]([^`'\"]*)[`'\"]",
    re.MULTILINE,
)


def _nearest_preceding(name: str, before: int, consts: list[tuple[int, str, str]]) -> str | None:
    """The value of the last ``name = 'literal'`` declared before position *before*.

    A file commonly declares more than one class, each with its own same-named
    ``BASE_PATH`` field — a flat "last declaration in the file wins" dict would
    silently resolve one class's calls using another class's prefix. Nearest
    preceding is right for the common shape (field declared near the top of the
    class, used by methods below it, next class repeats the pattern) without
    needing a real parser to track class boundaries.
    """
    candidates = [(pos, val) for pos, cname, val in consts if cname == name and pos < before]
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def _resolve_template_literal(raw: str, const_at: int, consts: list[tuple[int, str, str]]) -> str:
    """Substitute a known local string constant into a single `${NAME}` slot.

    Only ever substitutes the *whole* expression inside `${...}` against a plain
    identifier — `${BASE}` resolves, `${BASE}/${uuid}`'s two slots are handled
    independently, and anything more complex (`${a ? b : c}`) is left alone and
    falls through to the wildcard case, which is the safe default.
    """

    def _sub(match: re.Match) -> str:
        expr = match.group(1).strip()
        # `this.BASE_PATH` -> `BASE_PATH`: the class-field case.
        if expr.startswith("this."):
            expr = expr[len("this.") :]
        return _nearest_preceding(expr, const_at, consts) or _WILDCARD

    return _TEMPLATE_EXPR_RE.sub(_sub, raw)


def _resolve_axios_call_arg(
    literal: str | None, identifier: str | None, call_at: int, consts: list[tuple[int, str, str]]
) -> str | None:
    """Resolve an axios call's first argument to a path string, or ``None``.

    Handles both shapes: the path inline as a string/template literal, or built
    into a local variable first (``const endpoint = \\`/x/${id}\\`; ...
    axiosInstance.get(endpoint)``) — the latter is resolved one level (the
    variable's own declared value), then run through the same `${...}`
    resolution as an inline literal.
    """
    if literal is not None:
        return _resolve_template_literal(literal, call_at, consts)
    if identifier is not None:
        declared_value = _nearest_preceding(identifier, call_at, consts)
        if declared_value is None:
            return None
        return _resolve_template_literal(declared_value, call_at, consts)
    return None  # regex always yields one group or the other


def _normalize_frontend_path(raw: str) -> tuple[str, ...]:
    # Query strings are call parameters, not path segments — `/tasks?${x}` must
    # match the same route as a plain `/tasks` call.
    raw = raw.split("?", 1)[0]
    segments = [seg for seg in raw.split("/") if seg]
    return tuple(_WILDCARD if _WILDCARD in seg else seg for seg in segments)


@cache
def _scan_frontend_paths() -> set[tuple[str, ...]]:
    """Every path (as a normalized segment tuple) called from the frontend."""
    if not _FRONTEND_SRC.is_dir():
        pytest.fail(f"frontend source tree not found at {_FRONTEND_SRC}")

    used: set[tuple[str, ...]] = set()
    for path in _FRONTEND_SRC.rglob("*"):
        if path.suffix not in (".ts", ".svelte"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        consts = [(m.start(), m.group(1), m.group(2)) for m in _LOCAL_CONST_RE.finditer(text)]

        for match in _AXIOS_CALL_RE.finditer(text):
            resolved = _resolve_axios_call_arg(
                match.group(1), match.group(2), match.start(), consts
            )
            if not resolved or not resolved.startswith("/"):
                continue
            used.add(_normalize_frontend_path("/api" + resolved))
        for match in _ABSOLUTE_CALL_RE.finditer(text):
            resolved = _resolve_template_literal(match.group(1), match.start(), consts)
            used.add(_normalize_frontend_path(resolved))
        for match in _CSV_LINK_RE.finditer(text):
            used.add(_normalize_frontend_path(match.group(1)))

    return used


def _mounted_routes() -> list:
    """Every HTTP route — has both a ``path`` and a ``methods`` set.

    Excludes ``APIWebSocketRoute`` (``/api/ws``), which has no ``methods``: a
    WebSocket handshake has no per-route "has a caller" question to ask the way
    an HTTP verb does — it is instead just an entry in ``NO_FRONTEND_CALLER``,
    checked against ``_all_route_paths()`` (which does include it) for staleness.
    """
    from app.main import app

    return [r for r in app.routes if hasattr(r, "path") and hasattr(r, "methods")]


def _all_route_paths() -> set[str]:
    """Every mounted route's path, HTTP or WebSocket — for allow-list staleness checks."""
    from app.main import app

    return {r.path for r in app.routes if hasattr(r, "path")}


def _has_a_caller(route_path: str) -> bool:
    if route_path.startswith(_EXTERNAL_INTEGRATION_PREFIXES):
        return True
    if route_path in NO_FRONTEND_CALLER:
        return True
    return _normalize_backend_path(route_path) in _scan_frontend_paths()


def _api_route_paths() -> list[str]:
    return sorted({r.path for r in _mounted_routes() if r.path.startswith("/api/")})


@pytest.mark.parametrize("route_path", _api_route_paths())
def test_route_has_a_caller(route_path: str) -> None:
    assert _has_a_caller(route_path), (
        f"{route_path} has no frontend call site, is not a documented external-"
        "integration contract, and is not in NO_FRONTEND_CALLER. Wire a frontend "
        "call site, or add an allow-list entry with a reason naming the real caller."
    )


def test_no_frontend_caller_entries_are_real_routes() -> None:
    """A reviewed exception for a route that does not exist is a stale entry."""
    unknown = set(NO_FRONTEND_CALLER) - _all_route_paths()
    assert not unknown, f"NO_FRONTEND_CALLER names routes that no longer exist: {unknown}"


def test_declared_api_only_routes_have_no_frontend_caller() -> None:
    """A route declared B, M or C (no caller) that the SPA now calls has a stale entry."""
    declared = {k for k, v in NO_FRONTEND_CALLER.items() if v.startswith(("B:", "M:", "C:"))}
    assert declared, "no B/M/C declarations found: the verdict prefixes were renamed"
    called = sorted(k for k in declared if _normalize_backend_path(k) in _scan_frontend_paths())
    assert not called, (
        f"the frontend now calls these declared API-only routes; delete the entry: {called}"
    )


def test_scanner_finds_a_known_frontend_call() -> None:
    """Guard the guard: a scanner that silently matches nothing passes everything."""
    assert _scan_frontend_paths(), "no frontend API call sites parsed — scan is blind"
    assert ("api", "admin", "group-mappings") in _scan_frontend_paths(), (
        "AST scan found no frontend call to a route known to have a real UI "
        f"(groupMappings.ts). Parsed paths sample: {sorted(_scan_frontend_paths())[:10]}"
    )


@pytest.mark.parametrize(
    "source",
    [
        "axiosInstance\n    .get('/system/config/x')\n    .then((r) => r.data)",
        "axiosInstance\n  .post<Resp>(`/system/config/x`, body)",
        "axiosInstance.get('/system/config/x')",
    ],
    ids=["chained-on-new-line", "chained-with-generic", "inline"],
)
def test_scanner_reads_a_call_whatever_the_line_breaks(source: str) -> None:
    """Prettier puts a promise chain's method on its own line; that call is still a caller."""
    paths = [m.group(1) for m in _AXIOS_CALL_RE.finditer(source)]
    assert paths == ["/system/config/x"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "export const U = { a: '/api/admin/x/export.csv?kind=a' } as const;",
            ["/api/admin/x/export.csv"],
        ),
        ('<a href="/api/admin/x/export.csv">csv</a>', ["/api/admin/x/export.csv"]),
        ("const u = '/api/admin/x/export.json';", []),
    ],
    ids=["constant-with-query", "href", "not-a-csv"],
)
def test_scanner_reads_a_linked_csv_export(source: str, expected: list[str]) -> None:
    """A CSV export the browser downloads by link is a caller even though no axios call names it."""
    assert [m.group(1) for m in _CSV_LINK_RE.finditer(source)] == expected


def test_scanner_finds_a_known_backend_route() -> None:
    """Guard the guard, other direction: route enumeration must not be empty."""
    paths = _api_route_paths()
    assert len(paths) > 50, f"suspiciously few /api routes found: {len(paths)}"
    assert "/api/admin/group-mappings" in paths
