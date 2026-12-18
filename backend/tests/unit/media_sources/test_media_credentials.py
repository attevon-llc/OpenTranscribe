"""``MediaCredentials``: the value that carries a request's site login to a provider."""

from __future__ import annotations

import dataclasses

import pytest

from app.services.media_sources.protected_media_types import MediaCredentials

SECRET = "hunter2-not-a-real-password"


def test_the_password_never_appears_in_repr_or_str():
    login = MediaCredentials(username="alice", password=SECRET)

    assert SECRET not in repr(login)
    assert SECRET not in str(login)
    assert "alice" in repr(login)


def test_the_password_is_not_in_a_traceback_style_formatting():
    login = MediaCredentials(username="alice", password=SECRET)

    assert SECRET not in f"{login!r} {login}"
    assert SECRET not in repr([login])


@pytest.mark.parametrize("field", ["username", "password"])
def test_credentials_are_immutable(field):
    login = MediaCredentials(username="alice", password=SECRET)

    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(login, field, "other")


@pytest.mark.parametrize(("username", "password"), [(None, None), ("", ""), (None, ""), ("", None)])
def test_of_returns_none_when_the_request_carried_no_login(username, password):
    assert MediaCredentials.of(username, password) is None


@pytest.mark.parametrize(
    ("username", "password", "complete"),
    [("u", "p", True), ("u", None, False), (None, "p", False), ("u", "", False)],
)
def test_of_keeps_a_half_login_and_reports_completeness(username, password, complete):
    login = MediaCredentials.of(username, password)

    assert login is not None
    assert login.complete is complete


def test_each_missing_half_is_filled_from_the_fallback():
    request = MediaCredentials(username="req-user")
    stored = MediaCredentials(username="stored-user", password="stored-pass")

    merged = request.completed_from(stored)

    assert (merged.username, merged.password) == ("req-user", "stored-pass")
    assert merged.complete


def test_a_complete_login_ignores_the_fallback():
    request = MediaCredentials(username="u", password="p")
    stored = MediaCredentials(username="stored-user", password="stored-pass")

    assert request.completed_from(stored) == request


def test_no_fallback_leaves_the_login_as_it_is():
    request = MediaCredentials(username="u")

    assert request.completed_from(None) is request


def test_handoff_round_trip_keeps_the_queued_message_keys():
    login = MediaCredentials(username="alice", password=SECRET)

    payload = login.to_handoff()

    assert payload == {"media_username": "alice", "media_password": SECRET}
    assert MediaCredentials.from_handoff({k: str(v) for k, v in payload.items()}) == login


def test_an_empty_handoff_rebuilds_no_credentials():
    assert MediaCredentials.from_handoff({}) is None
