"""``tests/e2e/owned_profiles.py``: the profile helpers follow the routes the app has now.

``POST /speaker-profiles/speakers/{uuid}/assign-profile`` was deleted this release (the e2e
suites kept calling it and got 404), and ``GET /speaker-profiles/profiles`` answers a keyset page
``{"items", "next_cursor"}`` where a teardown still iterated it as a list (``AttributeError``
that masked the test's own failure). These tests check the requests the helpers send and how they
read the answers against a fake session; the live proof is the e2e run.
"""

from __future__ import annotations

import importlib
import sys
import warnings
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.unit


def _e2e_module(name: str) -> ModuleType:
    """An ``e2e/`` helper under the bare name the e2e suite imports it by."""
    e2e = str(Path(__file__).resolve().parents[2] / "e2e")
    if e2e not in sys.path:
        sys.path.insert(0, e2e)
    return importlib.import_module(name)


owned_profiles = _e2e_module("owned_profiles")

BACKEND = "http://stack.invalid"
SPEAKER = "11111111-1111-1111-1111-111111111111"
PROFILE = "22222222-2222-2222-2222-222222222222"


class FakeResponse:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body
        self.text = str(body)

    def json(self) -> Any:
        return self._body


class FakeSession:
    """Answers GET /profiles from a list of pages and records every call."""

    def __init__(self, post: FakeResponse | None = None, pages: list[FakeResponse] | None = None):
        self._post = post
        self._pages = list(pages or [])
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.gets: list[dict[str, Any]] = []
        self.deleted: list[str] = []

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.posts.append((url, kwargs))
        assert self._post is not None
        return self._post

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        assert url == f"{BACKEND}/api/speaker-profiles/profiles"
        self.gets.append(kwargs.get("params", {}))
        return self._pages.pop(0) if len(self._pages) > 1 else self._pages[0]

    def delete(self, url: str, **kwargs: Any) -> FakeResponse:
        self.deleted.append(url.rsplit("/", 1)[1])
        return FakeResponse(202, {})


def _profile(name: str, uuid: str) -> dict[str, str]:
    return {"name": name, "uuid": uuid}


def test_assign_posts_to_the_batch_route_that_exists() -> None:
    session = FakeSession(post=FakeResponse(200, {"updated_count": 1, "failed_count": 0}))

    owned_profiles.assign_speaker_to_profile(session, BACKEND, SPEAKER, PROFILE)

    ((url, kwargs),) = session.posts
    assert url == f"{BACKEND}/api/speaker-clusters/batch-verify"
    assert kwargs["json"] == {
        "speaker_uuids": [SPEAKER],
        "profile_uuid": PROFILE,
        "action": "assign",
    }


def test_assign_fails_on_a_route_that_is_gone() -> None:
    session = FakeSession(post=FakeResponse(404, {"detail": "Not Found"}))

    with pytest.raises(AssertionError, match="could not assign speaker"):
        owned_profiles.assign_speaker_to_profile(session, BACKEND, SPEAKER, PROFILE)


def test_assign_fails_on_a_200_that_linked_nothing() -> None:
    """batch-verify answers 200 with ``failed_count > 0`` for a refused speaker."""
    body = {"updated_count": 0, "failed_count": 1, "errors": ["Speaker not found"]}
    session = FakeSession(post=FakeResponse(200, body))

    with pytest.raises(AssertionError, match="was not linked"):
        owned_profiles.assign_speaker_to_profile(session, BACKEND, SPEAKER, PROFILE)


def test_delete_by_name_finds_a_profile_on_a_later_page() -> None:
    first = {"items": [_profile("other", "a")], "next_cursor": "c2"}
    second = {
        "items": [_profile("Other Two", "b"), _profile("  E2E-Propagated-x ", "target")],
        "next_cursor": None,
    }
    session = FakeSession(pages=[FakeResponse(200, first), FakeResponse(200, second)])

    owned_profiles.delete_profiles_named(session, BACKEND, "e2e-propagated-x")

    assert session.deleted == ["target"]
    assert session.gets[1]["cursor"] == "c2"


def test_delete_by_name_never_raises_on_the_old_list_shape() -> None:
    """The defect: a list body made ``profile.get`` run on a str and the teardown raised."""
    session = FakeSession(pages=[FakeResponse(200, ["items", "next_cursor"])])

    with pytest.warns(UserWarning, match="could not list profiles"):
        owned_profiles.delete_profiles_named(session, BACKEND, "e2e-propagated-x")

    assert session.deleted == []


def test_delete_by_name_warns_on_a_refused_listing() -> None:
    session = FakeSession(pages=[FakeResponse(500, {"detail": "boom"})])

    with pytest.warns(UserWarning, match="could not list profiles") as caught:
        owned_profiles.delete_profiles_named(session, BACKEND, "e2e-propagated-x")

    assert "500" in str(caught[0].message)
    assert session.deleted == []


def test_delete_by_name_stops_on_a_cursor_chain_that_never_ends() -> None:
    endless = FakeResponse(200, {"items": [], "next_cursor": "again"})
    session = FakeSession(pages=[endless])

    with pytest.warns(UserWarning, match="did not end"):
        owned_profiles.delete_profiles_named(session, BACKEND, "e2e-propagated-x")

    assert len(session.gets) == owned_profiles._PROFILE_PAGES_MAX


def test_delete_by_name_is_silent_when_the_listing_is_clean() -> None:
    session = FakeSession(pages=[FakeResponse(200, {"items": [], "next_cursor": None})])

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        owned_profiles.delete_profiles_named(session, BACKEND, "e2e-propagated-x")

    assert caught == []
    assert session.deleted == []
