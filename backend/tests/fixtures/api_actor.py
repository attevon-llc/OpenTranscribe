"""One signed-in caller bundled with the client, so a test names who acts, not how.

``as_owner`` is the standard test user, ``as_guest`` the second one. Both wrap the shared
``client`` and ``db_session``; the verb methods add the caller's auth headers, so a request
reads ``as_guest.post(url, json=body)``. A call can still pass ``headers=`` of its own, which
replaces the bundled ones (for an anonymous or foreign-token probe).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest


@dataclass
class ApiActor:
    """A user, the headers that authenticate them and the client and session they act through."""

    client: Any
    user: Any
    headers: dict[str, str]
    db: Any

    def __post_init__(self) -> None:
        # The shared header fixtures carry a ``_test_user_email`` note for tests; it is not a header.
        self.headers = {k: v for k, v in self.headers.items() if not k.startswith("_")}

    def request(self, method: str, url: str, **kwargs: Any):
        kwargs.setdefault("headers", self.headers)
        return self.client.request(method, url, **kwargs)

    def get(self, url: str, **kwargs: Any):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any):
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any):
        return self.request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any):
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any):
        return self.request("DELETE", url, **kwargs)


@pytest.fixture
def as_owner(client, normal_user, user_token_headers, db_session) -> ApiActor:
    """The standard test user."""
    return ApiActor(client, normal_user, user_token_headers, db_session)


@pytest.fixture
def as_guest(client, other_user, other_user_auth_headers, db_session) -> ApiActor:
    """The second test user: a stranger to ``as_owner`` until a share says otherwise."""
    return ApiActor(client, other_user, other_user_auth_headers, db_session)
