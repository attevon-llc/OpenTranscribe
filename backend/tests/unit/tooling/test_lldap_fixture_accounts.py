"""``tests/e2e/lldap_accounts.py``: the LLDAP fixture accounts exist before their passwords are set.

LLDAP v0.6.3 answers ``auth/opaque/register/start`` for a user that does not exist with 400, so
on a new lldap volume (every ``--fresh`` stack) ``lldap_set_password`` failed for every fixture
account and the LDAP login e2e cases ran against accounts with no password (wave Dec-13). The
helper creates what is missing over GraphQL. These tests check the requests it sends against a
fake LLDAP; the live proof is the e2e LDAP login run.
"""

from __future__ import annotations

import importlib
import io
import json
import sys
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit


def _e2e_module(name: str) -> ModuleType:
    """An ``e2e/`` helper under the bare name the e2e suite and the seeding script use."""
    e2e = str(Path(__file__).resolve().parents[2] / "e2e")
    if e2e not in sys.path:
        sys.path.insert(0, e2e)
    return importlib.import_module(name)


users = _e2e_module("ldap_fixture_users")
lldap_accounts = _e2e_module("lldap_accounts")

BASE = "http://127.0.0.1:27170"


class FakeLldap:
    """Answers the login and GraphQL requests the helper makes, from an in-memory directory."""

    def __init__(self, users_present: dict[str, set[str]], groups: dict[str, int]) -> None:
        self.users = {uid: set(g) for uid, g in users_present.items()}
        self.groups = dict(groups)
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.error: str | None = None

    def __call__(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        assert timeout > 0
        assert request.get_method() == "POST"
        assert isinstance(request.data, bytes)
        body = json.loads(request.data)
        headers = {k.lower(): v for k, v in request.header_items()}
        self.requests.append((request.full_url, headers, body))
        if request.full_url == f"{BASE}/auth/simple/login":
            return io.BytesIO(json.dumps({"token": "jwt"}).encode())
        assert request.full_url == f"{BASE}/api/graphql"
        if self.error is not None:
            return io.BytesIO(
                json.dumps({"data": None, "errors": [{"message": self.error}]}).encode()
            )
        return io.BytesIO(json.dumps({"data": self._answer(body)}).encode())

    def _answer(self, body: dict[str, Any]) -> dict[str, Any]:
        query, variables = body["query"], body["variables"]
        if "createGroup" in query:
            self.groups[variables["name"]] = len(self.groups) + 10
            return {"createGroup": {"id": self.groups[variables["name"]]}}
        if "createUser" in query:
            self.users[variables["user"]["id"]] = set()
            return {"createUser": {"id": variables["user"]["id"]}}
        if "addUserToGroup" in query:
            name = next(n for n, i in self.groups.items() if i == variables["groupId"])
            self.users[variables["userId"]].add(name)
            return {"addUserToGroup": {"ok": True}}
        return {
            "users": [
                {"id": uid, "groups": [{"displayName": g} for g in sorted(gs)]}
                for uid, gs in self.users.items()
            ],
            "groups": [{"id": i, "displayName": n} for n, i in self.groups.items()],
        }


def test_a_new_lldap_gets_every_fixture_group_account_and_membership() -> None:
    lldap = FakeLldap({"admin": {"lldap_admin"}}, {"lldap_admin": 1})

    done = lldap_accounts.ensure_fixture_accounts(BASE, lldap)

    login_url, login_headers, login_body = lldap.requests[0]
    assert login_url == f"{BASE}/auth/simple/login"
    assert login_body == {"username": "admin", "password": users.LLDAP_ADMIN_PASSWORD}
    assert "authorization" not in login_headers
    for _, headers, _ in lldap.requests[1:]:
        assert headers["authorization"] == "Bearer jwt"
        assert headers["content-type"] == "application/json"
    for fixture in users.FIXTURE_USERS:
        assert lldap.users[fixture.uid] == set(fixture.groups)
    created = [
        b["variables"]["user"] for _, _, b in lldap.requests[1:] if "createUser" in b["query"]
    ]
    assert created == [
        {"id": u.uid, "email": u.email, "displayName": u.display_name} for u in users.FIXTURE_USERS
    ]
    assert "group Admins" in done and "user ldap-negative" in done
    assert all(users.LLDAP_ADMIN_PASSWORD not in json.dumps(b) for _, _, b in lldap.requests[1:])


def test_a_seeded_lldap_is_only_read() -> None:
    present = {u.uid: set(u.groups) for u in users.FIXTURE_USERS}
    lldap = FakeLldap(present, {"Admins": 2, "Users": 3})

    assert lldap_accounts.ensure_fixture_accounts(BASE, lldap) == []
    assert len(lldap.requests) == 2, "login and one state query, no mutation"


def test_a_missing_membership_alone_is_added() -> None:
    present = {u.uid: set(u.groups) for u in users.FIXTURE_USERS}
    present["ldap-user"] = set()
    lldap = FakeLldap(present, {"Admins": 2, "Users": 3})

    assert lldap_accounts.ensure_fixture_accounts(BASE, lldap) == ["ldap-user in Users"]
    assert lldap.requests[-1][2]["variables"] == {"userId": "ldap-user", "groupId": 3}


def test_a_graphql_refusal_fails_the_script_without_printing_a_password(
    capsys: pytest.CaptureFixture[str],
) -> None:
    lldap = FakeLldap({}, {})
    lldap.error = "Entity not found: nope"

    assert lldap_accounts.main([BASE + "/"], lldap) == 1
    err = capsys.readouterr().err
    assert "Entity not found: nope" in err
    assert users.LLDAP_ADMIN_PASSWORD not in err
