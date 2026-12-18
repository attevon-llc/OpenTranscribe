"""Call contracts of the service-token branch and the token-decode arguments (mutation survivors).

Each test pins a value a caller cannot see from the return value alone: what
``authenticate_service_token`` receives, that a cookie-borne service token is dropped before
any verifier sees it, which purpose the accepted-algorithm list is asked for, the JWT id the
decoded token hands on, and the ``external_org_id`` a stand-in account without the attribute
yields.
"""

# mypy: disable-error-code="arg-type,comparison-overlap,index,attr-defined"
from __future__ import annotations

import pytest
from fastapi import HTTPException
from fastapi.security import SecurityScopes

from app.api.endpoints.auth import dependencies as deps_module
from app.api.endpoints.auth.dependencies import get_current_user
from app.api.endpoints.auth.dependencies import get_optional_current_user
from app.auth.direct_auth import create_access_token
from app.core.auth_types import TOKEN_TYPE_ACCESS
from app.core.config import settings
from app.schemas.user import TokenPayload
from tests.fixtures.jwt_compat import jwt
from tests.unit.auth_dependencies._helpers import _persist_user
from tests.unit.auth_dependencies._helpers import _real_request
from tests.unit.auth_dependencies._helpers import _request
from tests.unit.auth_dependencies._helpers import _user

SERVICE_TOKEN = "otst_" + "a" * 32 + "_" + "B" * 43


@pytest.fixture
def end_reads(monkeypatch) -> list[tuple]:
    calls: list[tuple] = []
    monkeypatch.setattr(deps_module, "end_read_transaction", lambda *a, **k: calls.append(a))
    return calls


class TestServiceTokenBranchOfGetCurrentUser:
    def test_the_resolver_gets_the_request_session_token_and_declared_scopes(
        self, db_session, end_reads, monkeypatch
    ):
        seen: list[tuple] = []
        principal = _user()

        def _resolver(*args):
            seen.append(args)
            return principal

        monkeypatch.setattr(deps_module, "authenticate_service_token", _resolver)
        request = _request()

        got = get_current_user(
            request=request,
            token=SERVICE_TOKEN,
            db=db_session,
            security_scopes=SecurityScopes(scopes=["files:read", "files:write"]),
        )

        assert got is principal
        assert len(seen) == 1
        got_request, got_db, got_token, got_scopes = seen[0]
        assert got_request is request
        assert got_db is db_session
        assert got_token == SERVICE_TOKEN
        assert got_scopes == ["files:read", "files:write"]
        assert isinstance(got_scopes, list)
        assert end_reads == [(db_session, principal)]

    def test_a_route_declaring_no_scope_hands_the_resolver_an_empty_list(
        self, db_session, end_reads, monkeypatch
    ):
        seen: list[tuple] = []

        def _resolver(*args):
            seen.append(args)
            return _user()

        monkeypatch.setattr(deps_module, "authenticate_service_token", _resolver)

        get_current_user(request=_request(), token=SERVICE_TOKEN, db=db_session)

        assert seen[0][3] == []

    def test_a_service_token_in_the_cookie_is_refused_and_never_offered_to_a_verifier(
        self, db_session, monkeypatch
    ):
        import app.api.cookies as cookies_module

        monkeypatch.setattr(cookies_module, "get_access_token_from_cookie", lambda r: SERVICE_TOKEN)
        offered: list[str] = []
        monkeypatch.setattr(
            deps_module, "_authenticate_external_token", lambda r, t, d: offered.append(t)
        )
        resolved: list[tuple] = []
        monkeypatch.setattr(
            deps_module, "authenticate_service_token", lambda *a: resolved.append(a)
        )

        with pytest.raises(HTTPException) as exc:
            get_current_user(request=_request(), token=None, db=db_session)

        assert exc.value.status_code == 401
        assert offered == []
        assert resolved == []


class TestAcceptedAlgorithmsArePurposeBound:
    @pytest.fixture
    def asked(self, monkeypatch) -> list:
        calls: list = []
        real = deps_module.accepted_algorithms

        def _spy(token_type):
            calls.append(token_type)
            return real(token_type)

        monkeypatch.setattr(deps_module, "accepted_algorithms", _spy)
        return calls

    def test_get_current_user_asks_for_the_access_token_algorithms(self, db_session, asked):
        user = _persist_user(db_session)
        token = create_access_token({"sub": str(user.uuid), "role": "user"})

        get_current_user(request=_request(), token=token, db=db_session)

        assert asked == [TOKEN_TYPE_ACCESS]

    def test_get_optional_current_user_asks_for_the_access_token_algorithms(
        self, db_session, asked
    ):
        user = _persist_user(db_session)
        token = create_access_token({"sub": str(user.uuid), "role": "user"})
        request = _real_request(headers=[(b"authorization", f"Bearer {token}".encode())])

        assert get_optional_current_user(request=request, db=db_session) is not None
        assert asked == [TOKEN_TYPE_ACCESS]


class TestJtiReachesTheUserLoader:
    def test_the_token_jti_is_in_the_payload_handed_to_the_loader(self, db_session, monkeypatch):
        user = _persist_user(db_session)
        token = create_access_token({"sub": str(user.uuid), "role": "user"})
        expected_jti = jwt.decode(
            token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM]
        )["jti"]
        payloads: list[TokenPayload] = []
        real = deps_module._load_token_user

        def _spy(request, db, user_uuid, user_role, token_data, exc):
            payloads.append(token_data)
            return real(request, db, user_uuid, user_role, token_data, exc)

        monkeypatch.setattr(deps_module, "_load_token_user", _spy)

        get_current_user(request=_request(), token=token, db=db_session)

        assert expected_jti
        assert payloads[0].jti == expected_jti
        assert payloads[0].sub == str(user.uuid)


class TestAccountWithoutExternalOrgId:
    def test_get_current_user_records_no_org_for_an_account_lacking_the_attribute(
        self, db_session, monkeypatch
    ):
        account = _user()
        del account.external_org_id
        monkeypatch.setattr(deps_module, "get_user_by_uuid", lambda db, u: account)
        token = create_access_token({"sub": str(account.uuid), "role": "user"})
        request = _request()

        got = get_current_user(request=request, token=token, db=db_session)

        assert got is account
        assert request.state.org_id is None
        assert request.state.user_id == account.id

    def test_optional_external_identity_records_no_org_for_an_account_lacking_the_attribute(
        self, db_session, monkeypatch
    ):
        from app.auth import external_sync
        from app.auth.provider_registry import ExternalIdentity
        from app.auth.provider_registry import register_verifier

        account = _user()
        del account.external_org_id
        identity = ExternalIdentity(
            provider="oidc",
            external_id="ext_noorg",
            email="noorg@example.com",
            full_name="No Org",
            org_id=None,
            email_verified=True,
        )

        class _Verifier:
            def verify(self, token, request):
                return identity

        register_verifier("oidc", _Verifier())
        monkeypatch.setattr(external_sync, "sync_external_user_to_db", lambda db, i: account)
        monkeypatch.setattr(deps_module, "admitted_on_optional_auth", lambda *a: True)
        monkeypatch.setattr(deps_module, "end_read_transaction", lambda *a, **k: None)
        request = _real_request(headers=[(b"authorization", b"Bearer opaque")])

        account_id = account.id

        got = get_optional_current_user(request=request, db=db_session)

        assert got is account
        assert request.state.org_id is None
        assert request.state.user_id == account_id


class TestOptionalAuthIgnoresServiceTokens:
    def test_a_service_token_header_is_anonymous_and_never_offered_to_a_verifier(
        self, db_session, monkeypatch
    ):
        from app.auth import provider_registry

        offered: list[str] = []
        monkeypatch.setattr(provider_registry, "has_verifiers", lambda: True)
        monkeypatch.setattr(
            provider_registry, "verify_external_token", lambda t, r: offered.append(t)
        )
        request = _real_request(headers=[(b"authorization", f"Bearer {SERVICE_TOKEN}".encode())])

        assert get_optional_current_user(request=request, db=db_session) is None
        assert offered == []

    def test_a_non_service_token_is_still_read(self):
        request = _real_request(headers=[(b"authorization", b"Bearer plain.jwt.value")])

        assert deps_module._optional_session_token(request) == "plain.jwt.value"
        assert deps_module._optional_session_token(_real_request()) is None
