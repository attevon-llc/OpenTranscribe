"""``GET /collections?sort=usage``: most visible files first, keyset-paged on (count, id).

The collection pickers (filter and editor) used to sort the loaded list by ``media_count``
themselves; the server now sends that order. Needs the migrated Postgres.
"""

from __future__ import annotations

from fixtures.keyset_walk import api_fetch
from fixtures.keyset_walk import walk_pages
from fixtures.media_rows import add_collection
from fixtures.media_rows import add_media_file


def _collections_with_counts(db_session, owner, counts: dict[str, int]) -> dict[str, str]:
    """Collections named ``key`` holding ``value`` files each; returns name -> uuid."""
    made = {}
    for name, count in counts.items():
        files = [add_media_file(db_session, owner.id, prefix=f"{name}-{i}") for i in range(count)]
        made[name] = str(add_collection(db_session, owner, files, name=name).uuid)
    return made


def test_usage_orders_by_member_count_then_creation(
    client, user_token_headers, normal_user, db_session
):
    made = _collections_with_counts(
        db_session, normal_user, {"su-one": 1, "su-three": 3, "su-none": 0, "su-one-b": 1}
    )

    response = client.get(
        "/api/collections",
        params={"ownership": "mine", "sort": "usage"},
        headers=user_token_headers,
    )

    assert response.status_code == 200, response.text
    items = [i for i in response.json()["items"] if i["uuid"] in made.values()]
    assert [(i["name"], i["media_count"]) for i in items] == [
        ("su-three", 3),
        ("su-one", 1),
        ("su-one-b", 1),
        ("su-none", 0),
    ]


def test_usage_pages_walk_every_collection_once_in_order(
    client, user_token_headers, normal_user, db_session
):
    made = _collections_with_counts(
        db_session, normal_user, {"sp-a": 2, "sp-b": 0, "sp-c": 4, "sp-d": 2, "sp-e": 1}
    )
    fetch = api_fetch(
        client,
        "/api/collections",
        params={"ownership": "all", "sort": "usage", "limit": 2},
        headers=user_token_headers,
    )

    seen = [k for k in walk_pages(fetch) if k in made.values()]

    order = ["sp-c", "sp-a", "sp-d", "sp-e", "sp-b"]
    assert seen == [made[name] for name in order]


def test_an_id_cursor_is_refused_by_the_usage_order(
    client, user_token_headers, normal_user, db_session
):
    _collections_with_counts(db_session, normal_user, {"sx-a": 0, "sx-b": 0})
    first = client.get(
        "/api/collections", params={"limit": 1, "ownership": "mine"}, headers=user_token_headers
    ).json()
    assert first["next_cursor"]
    response = client.get(
        "/api/collections",
        params={"limit": 1, "ownership": "mine", "sort": "usage", "cursor": first["next_cursor"]},
        headers=user_token_headers,
    )
    assert response.status_code == 422, response.text


def test_an_unknown_sort_is_422(client, user_token_headers):
    response = client.get("/api/collections", params={"sort": "name"}, headers=user_token_headers)
    assert response.status_code == 422, response.text
