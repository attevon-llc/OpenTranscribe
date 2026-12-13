"""Create the LLDAP fixture accounts and their groups, so their passwords can be set.

``seed_ldap_fixture_users`` (``scripts/lib/dev-test-overlays.sh``) sets each fixture account's
password with ``lldap_set_password``. On an LLDAP whose volume is new (every ``--fresh`` stack)
the accounts do not exist yet, and LLDAP v0.6.3 answers the password registration with
``400 Bad Request``: ``opaque_register_start`` looks the user's groups up first, and a missing
user is ``DomainError::EntityNotFound``, which its ``error_to_http_response`` maps to 400
(``server/src/auth_service.rs``, ``server/src/tcp_server.rs``,
``crates/sql-backend-handler/src/sql_user_backend_handler.rs`` at tag v0.6.3). So every gate on
a fresh stack ran the LDAP login e2e cases against accounts with no password (wave Dec-13).

This module creates what is missing through LLDAP's GraphQL API (``schema.graphql`` at v0.6.3:
``createGroup(name)``, ``createUser(user: CreateUserInput!)``, ``addUserToGroup(userId,
groupId)``), after reading what exists, so it is idempotent and any GraphQL error is a real one.
It never handles a fixture password: those stay with ``lldap_set_password``.

Run as a script by the seeding: ``python lldap_accounts.py <lldap base url>``.
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from typing import Any

from ldap_fixture_users import FIXTURE_USERS
from ldap_fixture_users import LLDAP_ADMIN_PASSWORD
from ldap_fixture_users import LLDAP_ADMIN_USER
from ldap_fixture_users import LLDAP_BASE_DN
from ldap_fixture_users import LLDAP_BIND_DN

#: ``urllib.request.urlopen``'s shape: a request in, a response with ``read()`` out.
Opener = Callable[..., Any]

TIMEOUT_S = 10

_STATE = "{ users { id groups { displayName } } groups { id displayName } }"
_CREATE_GROUP = "mutation ($name: String!) { createGroup(name: $name) { id displayName } }"
_CREATE_USER = "mutation ($user: CreateUserInput!) { createUser(user: $user) { id } }"
_ADD_TO_GROUP = (
    "mutation ($userId: String!, $groupId: Int!) { addUserToGroup(userId: $userId, "
    "groupId: $groupId) { ok } }"
)


class LldapError(RuntimeError):
    """LLDAP refused a request; the message never carries a password."""


def _post(opener: Opener, url: str, body: dict[str, Any], token: str | None = None) -> Any:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    with opener(request, timeout=TIMEOUT_S) as response:
        return json.loads(response.read())


def admin_token(base_url: str, opener: Opener) -> str:
    """A JWT for LLDAP's bootstrap admin (``POST /auth/simple/login``)."""
    answer = _post(
        opener,
        f"{base_url}/auth/simple/login",
        {"username": LLDAP_ADMIN_USER, "password": LLDAP_ADMIN_PASSWORD},
    )
    token = answer.get("token") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not token:
        raise LldapError("LLDAP login answered without a token")
    return token


def graphql(
    base_url: str, token: str, query: str, variables: dict[str, Any], opener: Opener
) -> dict[str, Any]:
    """``data`` of one GraphQL request; a response with ``errors`` raises."""
    answer = _post(
        opener, f"{base_url}/api/graphql", {"query": query, "variables": variables}, token
    )
    if answer.get("errors"):
        messages = "; ".join(str(e.get("message", e)) for e in answer["errors"])
        raise LldapError(f"LLDAP GraphQL refused the request: {messages}")
    data: dict[str, Any] = answer["data"]
    return data


def ensure_fixture_accounts(base_url: str, opener: Opener = urllib.request.urlopen) -> list[str]:
    """Create the missing fixture groups, accounts and memberships; return what was done."""
    token = admin_token(base_url, opener)
    state = graphql(base_url, token, _STATE, {}, opener)
    group_ids = {g["displayName"]: int(g["id"]) for g in state["groups"]}
    members = {u["id"]: {g["displayName"] for g in u["groups"]} for u in state["users"]}
    done: list[str] = []

    for name in sorted({g for user in FIXTURE_USERS for g in user.groups} - group_ids.keys()):
        created = graphql(base_url, token, _CREATE_GROUP, {"name": name}, opener)
        group_ids[name] = int(created["createGroup"]["id"])
        done.append(f"group {name}")

    for user in FIXTURE_USERS:
        if user.uid not in members:
            account = {"id": user.uid, "email": user.email, "displayName": user.display_name}
            graphql(base_url, token, _CREATE_USER, {"user": account}, opener)
            members[user.uid] = set()
            done.append(f"user {user.uid}")
        for name in user.groups:
            if name not in members[user.uid]:
                variables = {"userId": user.uid, "groupId": group_ids[name]}
                graphql(base_url, token, _ADD_TO_GROUP, variables, opener)
                done.append(f"{user.uid} in {name}")
    return done


def seed_fixture_accounts(
    base_url: str, ldap_port: int, opener: Opener = urllib.request.urlopen
) -> None:
    """Create the missing accounts, then set every fixture password (``ldappasswd``, plain LDAP).

    For a test that needs the accounts to exist and bind: ``scripts/lib/dev-test-overlays.sh``
    does the same before pytest starts, but a run that starts the stack with
    ``./opentr.sh start dev --with-ldap-test`` and calls pytest directly never passes through it.
    Idempotent. ``ldappasswd`` (``ldap-utils``) reaches the overlay's host-only plaintext port,
    which is for seeding and nothing else; the backend itself binds over verified LDAPS.
    """
    ensure_fixture_accounts(base_url, opener)
    for user in FIXTURE_USERS:
        subprocess.run(
            [
                "ldappasswd",
                "-H",
                f"ldap://localhost:{ldap_port}",
                "-D",
                LLDAP_BIND_DN,
                "-w",
                LLDAP_ADMIN_PASSWORD,
                "-s",
                user.password,
                f"uid={user.uid},ou=people,{LLDAP_BASE_DN}",
            ],
            check=True,
            capture_output=True,
        )


def main(argv: list[str], opener: Opener = urllib.request.urlopen) -> int:
    """``lldap_accounts.py <base url>``: 0 with what was done, 1 with LLDAP's refusal."""
    if len(argv) != 1:
        print("usage: lldap_accounts.py <lldap base url>", file=sys.stderr)
        return 2
    try:
        done = ensure_fixture_accounts(argv[0].rstrip("/"), opener)
    except (LldapError, OSError, ValueError, KeyError) as exc:
        print(f"could not create the LLDAP fixture accounts: {exc}", file=sys.stderr)
        return 1
    print(", ".join(done) if done else "all present")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
