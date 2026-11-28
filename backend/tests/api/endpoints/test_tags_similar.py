"""``GET /api/tags/similar``: the existing tag a typed name most likely means.

The editor asks this before it creates a tag, so the answer must match what creating would
resolve onto: only tags the caller can attach (their own and the shared vocabulary), the
name cleaned the way a stored name is, and a tag from another account never offered.
"""

from __future__ import annotations

import pytest
from fixtures.tag_world import make_tag
from fixtures.tag_world import word

URL = "/api/tags/similar"


def _ask(client, headers, name: str):
    return client.get(URL, headers=headers, params={"name": name})


def test_the_route_needs_a_signed_in_user(client):
    assert _ask(client, None, "anything").status_code == 401


def test_a_name_that_folds_onto_a_tag_answers_that_tag(
    client, db_session, normal_user, user_token_headers
):
    stem = word("fold")
    tag = make_tag(db_session, f"{stem}-q3 review", user_id=normal_user.id)

    response = _ask(client, user_token_headers, f"{stem.upper()}_Q3  Review")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"uuid", "name", "source", "ownership", "can_write"}
    assert (body["uuid"], body["name"]) == (str(tag.uuid), tag.name)
    assert (body["ownership"], body["can_write"]) == ("mine", True)


def test_a_near_miss_answers_the_closest_existing_tag(
    client, db_session, normal_user, user_token_headers
):
    stem = word("near")
    tag = make_tag(db_session, f"{stem} quarterly earnings", user_id=normal_user.id)

    response = _ask(client, user_token_headers, f"{stem} quarterly earning")

    assert response.status_code == 200, response.text
    assert response.json()["uuid"] == str(tag.uuid)


def test_a_name_with_nothing_alike_answers_null(
    client, db_session, normal_user, user_token_headers
):
    make_tag(db_session, word("lonely"), user_id=normal_user.id)

    response = _ask(client, user_token_headers, "zzzz completely different qqqq")

    assert (response.status_code, response.json()) == (200, None)


def test_a_name_that_folds_to_nothing_answers_null(client, user_token_headers):
    response = _ask(client, user_token_headers, "---")

    assert (response.status_code, response.json()) == (200, None)


def test_the_shared_vocabulary_is_offered_and_reported_as_system(
    client, db_session, user_token_headers
):
    system = make_tag(db_session, word("shared-vocab"), user_id=None)

    body = _ask(client, user_token_headers, system.name).json()

    assert (body["uuid"], body["ownership"], body["can_write"]) == (
        str(system.uuid),
        "system",
        False,
    )


def test_another_accounts_tag_is_never_offered(client, db_session, other_user, user_token_headers):
    theirs = make_tag(db_session, word("private"), user_id=other_user.id)

    response = _ask(client, user_token_headers, theirs.name)

    assert (response.status_code, response.json()) == (200, None)


def test_an_over_long_name_is_cut_to_the_stored_length_before_comparing(
    client, db_session, normal_user, user_token_headers
):
    stem = word("long")
    stored = (stem + " " + "y" * 60)[:50]
    tag = make_tag(db_session, stored, user_id=normal_user.id)

    response = _ask(client, user_token_headers, stem + " " + "y" * 200)

    assert response.status_code == 200, response.text
    assert response.json()["uuid"] == str(tag.uuid)


@pytest.mark.parametrize("name", ["", "x" * 501])
def test_a_missing_or_unbounded_name_is_a_422(client, user_token_headers, name):
    assert _ask(client, user_token_headers, name).status_code == 422
