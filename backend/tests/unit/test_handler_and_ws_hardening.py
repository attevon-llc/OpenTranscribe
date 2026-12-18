"""Handler correctness, WebSocket auth, and startup assertions (#284 A0.6/A0.7/A0.8).

A0.6 — `clear_video_cache` wrapped their ownership lookup in a
broad `except Exception`, so a legitimate 403/404 from `get_media_file_by_uuid` was
re-wrapped as a 500 (hiding the authz result) and the handler then referenced the
still-unassigned `file_id` in its own log line, crashing a second time with `NameError`.

A0.7 — the WebSocket local-JWT path skipped the `is_active` and token-revocation checks
that the HTTP path performs, so a revoked token or a deactivated account still opened a
socket and kept receiving that user's events.

A0.8 — `TESTING=true` makes `get_current_user` fabricate a user from the token UUID when
the DB lookup fails; outside tests that is an authentication bypass.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING
from typing import cast

import pytest

from tests.fixtures.helpers import does_not_raise
from tests.fixtures.helpers import fake_websocket

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.user import User

# ── A0.6: authorization must not be swallowed ────────────────────────────────────


@pytest.mark.parametrize("func_name", ["clear_video_cache"])
def test_ownership_lookup_is_outside_the_try(func_name):
    """The lookup must precede the try, so its HTTPException propagates untouched."""
    from app.api.endpoints import files as files_module

    source = inspect.getsource(getattr(files_module, func_name))
    lookup_at = source.index("get_media_file_by_uuid(")
    try_at = source.index("\n    try:")

    assert lookup_at < try_at, (
        f"{func_name}: the ownership lookup is still inside the try block, so a 403/404 "
        "will be re-wrapped as a 500"
    )


@pytest.mark.parametrize("func_name", ["clear_video_cache"])
def test_http_exceptions_are_re_raised(func_name):
    from app.api.endpoints import files as files_module

    source = inspect.getsource(getattr(files_module, func_name))
    assert "except (HTTPException, DomainError):" in source, (
        f"{func_name} must re-raise HTTPException"
    )


@pytest.mark.parametrize("func_name", ["clear_video_cache"])
def test_file_id_is_assigned_before_the_handler_can_log_it(func_name):
    """The NameError half: file_id was logged in a handler that could run before it existed.

    Matched by AST, not by source text. This asserted
    ``source.index("file_id = db_file.id")`` and broke the moment the assignment was
    written ``file_id = int(db_file.id)`` — the invariant was intact, the literal was not.
    A guard that fails on a cast is a guard people delete.
    """
    import ast
    import textwrap

    from app.api.endpoints import files as files_module

    source = textwrap.dedent(inspect.getsource(getattr(files_module, func_name)))
    fn = ast.parse(source).body[0]

    assigns = [
        node.lineno
        for node in ast.walk(fn)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id == "file_id"
    ]
    assert assigns, f"{func_name} never assigns file_id, but its error handler logs it"

    handlers = [
        node.lineno
        for node in ast.walk(fn)
        if isinstance(node, ast.ExceptHandler)
        and isinstance(node.type, ast.Name)
        and node.type.id == "Exception"
    ]
    assert handlers, f"{func_name} has no broad except handler — update this guard"

    assert min(assigns) < min(handlers), (
        f"{func_name}: file_id is assigned at line {min(assigns)} but the broad handler "
        f"starts at {min(handlers)} — the handler can run before file_id exists and raise "
        "NameError while trying to log the real failure"
    )


@pytest.mark.parametrize("func_name", ["clear_video_cache"])
def test_internal_error_detail_does_not_leak_exception_text(func_name):
    """500 bodies should not echo str(e) back to the caller."""
    from app.api.endpoints import files as files_module

    source = inspect.getsource(getattr(files_module, func_name))
    assert "{str(e)}" not in source, f"{func_name} leaks raw exception text in its 500 detail"


# ── A0.7: WebSocket auth parity with HTTP ────────────────────────────────────────


def test_websocket_auth_checks_is_active_and_revocation():
    import app.api.websockets.handshake as handshake_websockets
    from app.auth.token_service import TokenService

    source = inspect.getsource(handshake_websockets._try_authenticate_token)
    verdict = inspect.getsource(TokenService.access_token_revoked)

    assert "access_token_revoked" in source, "WS auth must take the shared revocation verdict"
    assert "self.is_token_revoked(" in verdict, "the shared verdict must check the blacklist"
    assert "is_active" in source, "WS auth must reject deactivated accounts"


def test_websocket_auth_returns_none_for_inactive_user(monkeypatch):
    """A deactivated account must not open a socket even with a valid token."""
    from types import SimpleNamespace

    import app.api.websockets.handshake as handshake_websockets

    inactive = SimpleNamespace(is_active=False, uuid="u-1")

    class _Query:
        def filter(self, *a, **k):
            return self

        def first(self):
            return inactive

    db = cast("Session", SimpleNamespace(query=lambda *a, **k: _Query()))

    monkeypatch.setattr(handshake_websockets, "verify_token", lambda t: {"sub": "u-1", "jti": None})
    import app.auth.provider_registry as _registry

    monkeypatch.setattr(_registry, "has_verifiers", lambda: False)

    assert handshake_websockets._try_authenticate_token("tok", db, fake_websocket()) is None


def test_websocket_auth_returns_none_for_revoked_token(monkeypatch):
    from types import SimpleNamespace

    import app.api.websockets.handshake as handshake_websockets
    from app.core.config import settings

    active = SimpleNamespace(is_active=True, uuid="u-1", auth_type="local")

    class _Query:
        def filter(self, *a, **k):
            return self

        def first(self):
            return active

    db = cast("Session", SimpleNamespace(query=lambda *a, **k: _Query()))

    monkeypatch.setattr(settings, "TOKEN_REVOCATION_ENABLED", True)
    monkeypatch.setattr(
        handshake_websockets, "verify_token", lambda t: {"sub": "u-1", "jti": "abcd1234"}
    )
    import app.auth.provider_registry as _registry

    monkeypatch.setattr(_registry, "has_verifiers", lambda: False)
    monkeypatch.setattr(
        handshake_websockets.token_service, "is_token_revoked", lambda jti, **_kw: True
    )

    assert handshake_websockets._try_authenticate_token("tok", db, fake_websocket()) is None


def test_websocket_auth_accepts_active_user_with_valid_token(monkeypatch):
    from types import SimpleNamespace

    import app.api.websockets.handshake as handshake_websockets
    from app.core.config import settings

    active = SimpleNamespace(is_active=True, uuid="u-1", auth_type="local")

    class _Query:
        def filter(self, *a, **k):
            return self

        def first(self):
            return active

    db = cast("Session", SimpleNamespace(query=lambda *a, **k: _Query()))

    monkeypatch.setattr(settings, "TOKEN_REVOCATION_ENABLED", True)
    monkeypatch.setattr(
        handshake_websockets, "verify_token", lambda t: {"sub": "u-1", "jti": "abcd1234"}
    )
    import app.auth.provider_registry as _registry

    monkeypatch.setattr(_registry, "has_verifiers", lambda: False)
    monkeypatch.setattr(
        handshake_websockets.token_service, "is_token_revoked", lambda jti, **_kw: False
    )

    assert handshake_websockets._try_authenticate_token("tok", db, fake_websocket()) is cast(
        "User", active
    )


@pytest.mark.asyncio
async def test_websocket_endpoint_survives_session_close(db_session, normal_user, monkeypatch):
    """Regression test: websocket_endpoint() itself must survive its own auth check.

    websocket_endpoint() used to take ``db: Session = Depends(get_db)`` at the function
    level. For an HTTP route that dependency is released right after the response, but
    for a WebSocket route FastAPI only releases it when the handler *returns* — i.e. not
    until the client disconnects, which can be hours later. That held a pooled DB
    connection (and, worse, an uncommitted transaction — the auth query was never
    committed) open for the connection's entire lifetime, which is exactly what let a
    long-lived socket's leftover transaction block a schema migration waiting on the
    same table (found via live traffic during the v0.5.0 dependency-upgrade session).

    The fix scopes DB access to just the auth check via ``session_scope()``, which
    commits and closes immediately. But that commit expires every attribute on the
    returned ORM object by SQLAlchemy's default ``expire_on_commit``, and the only
    attribute touched afterward (``user.id``, for ``manager.connect`` and
    ``manager.disconnect``) then raised ``DetachedInstanceError`` on the now-closed
    session — caught live, not by any existing test. The fix for *that* is
    ``db.expunge(user)`` before each auth block exits/commits.

    Calls the real ``websocket_endpoint()`` directly with a minimal fake ``WebSocket``.

    ⚠️ The "unrelated, unexplained clean disconnect" this docstring used to blame for
    not using Starlette's ``TestClient.websocket_connect`` was **explained** while
    fixing issue #903: the route is mounted at ``/api/ws``, and a websocket to an
    unmatched path is closed by Starlette's router with a clean **1000**. The real
    route IS drivable end to end — ``tests/api/test_ws_origin_gate.py`` does it. The
    fake ``WebSocket`` is kept here because this test needs to observe
    ``DetachedInstanceError`` around a bridged session, not because the ASGI path
    does not work.

    This still exercises the unmodified function body end to end, so removing either
    ``db.expunge(user)`` call reintroduces the exact crash and fails this test.
    """
    import contextlib
    from unittest.mock import AsyncMock

    from fastapi import WebSocketDisconnect
    from sqlalchemy.orm import Session

    import app.api.websockets.endpoint as endpoint_websockets
    import app.api.websockets.handshake as handshake_websockets
    import app.api.websockets.redis_bridge as redis_bridge_websockets
    from app.auth.direct_auth import create_access_token

    # session_scope() normally opens its own SessionLocal() connection, which can't see
    # normal_user (created on the test's savepoint-isolated db_session, never really
    # committed). A session bound to db_session's own connection shares that same
    # transaction/savepoint — so it CAN see normal_user — while still being a distinct
    # Session object that can be genuinely committed and closed, the same way the real
    # session_scope() is. That distinction matters here: DetachedInstanceError only
    # fires once a session is truly gone, not merely committed, and db_session itself
    # can't be closed without breaking the rest of the fixture/test machinery.
    @contextlib.contextmanager
    def _fake_session_scope():
        scoped = Session(bind=db_session.connection())
        try:
            yield scoped
            scoped.commit()
        finally:
            scoped.close()

    monkeypatch.setattr(handshake_websockets, "session_scope", _fake_session_scope)
    # Not exercising Redis pub/sub here — irrelevant to the DB session bug, and a real
    # subscribe attempt against an unreachable Redis would just add unrelated noise.
    monkeypatch.setattr(redis_bridge_websockets, "setup_redis", lambda: None)

    token = create_access_token({"sub": str(normal_user.uuid), "role": normal_user.role})

    fake_ws = AsyncMock()
    fake_ws.cookies = {"access_token": token}
    # A REAL mapping, not the AsyncMock's auto-attribute: the Origin gate added for
    # issue #903 calls headers.get("origin") before accept(), and an AsyncMock hands
    # back a coroutine that reads as a present-but-foreign origin — the endpoint would
    # then close 4403 and never reach the session handling this test is about. Empty
    # headers spell the non-browser client the gate allows.
    fake_ws.headers = {}
    # Ends the message loop immediately via the same path a real client disconnect
    # takes, exercising manager.disconnect(websocket, user.id) too — the second of the
    # two user.id accesses that follow the auth check.
    fake_ws.receive_text = AsyncMock(side_effect=WebSocketDisconnect())

    # No exception — especially no DetachedInstanceError — means both auth-block
    # expunges are doing their job.
    with does_not_raise("the endpoint must survive the session closing under it"):
        await endpoint_websockets.websocket_endpoint(fake_ws)


# ── A0.8: startup assertions ─────────────────────────────────────────────────────


def test_testing_shortcuts_are_inert_when_hardened(monkeypatch):
    """TESTING=true enables a mock-user auth fallback; is_hardened must disable it.

    Enforcement is at the USE site rather than a boot refusal, because the secrets-guard
    suite legitimately simulates production while conftest sets TESTING process-wide.
    """
    from pathlib import Path

    from app.api.endpoints import auth as auth_package

    # auth is a package, so scan every module in it rather than __init__ alone.
    source = "\n".join(
        p.read_text() for p in sorted(Path(auth_package.__file__).parent.glob("*.py"))
    )
    testing_gates = source.count("testing_mode()")
    guarded = source.count("and not settings.is_hardened")

    assert testing_gates > 0, "TESTING gate not found — did it move?"
    assert guarded >= testing_gates, (
        "every TESTING auth shortcut must also require `not settings.is_hardened`"
    )


def test_hardened_refuses_wildcard_cors_with_credentials(monkeypatch):
    from app.core.config import settings
    from app.core.startup_validation import _validate_production_secrets
    from app.core.startup_validation import service_credential_settings

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "a-real-and-sufficiently-long-secret")
    monkeypatch.setattr(settings, "ENCRYPTION_KEY", "a-real-and-sufficiently-long-key")
    monkeypatch.setattr(settings, "REDIS_PASSWORD", "redis-pass")
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(service_credential_settings, "FLOWER_PASSWORD", "a-strong-flower-password")
    monkeypatch.setattr(service_credential_settings, "MINIO_KMS_AUTO_ENCRYPTION", "on")
    monkeypatch.setenv("TESTING", "False")
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["https://app.example.com", "*"])

    with pytest.raises(ValueError, match="CORS"):
        _validate_production_secrets()


def test_development_tolerates_testing_flag_and_wildcard(monkeypatch):
    """The test suite itself sets TESTING=true — dev must not refuse to boot."""
    from app.core.config import settings
    from app.core.startup_validation import _validate_production_secrets

    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["*"])
    monkeypatch.setenv("TESTING", "true")

    with does_not_raise("development tolerates TESTING plus a wildcard origin"):
        _validate_production_secrets()  # must not raise
