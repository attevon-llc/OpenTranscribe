"""Pins for tag-route behaviour no other test covers.

Held files answer 409 before the request is inspected, a support grant never touches the list
cache, the unused list carries ownership and write rights, and ``/for-files`` gates a repeated
uuid once.
"""

from __future__ import annotations

import pytest
from fixtures.tag_world import attach
from fixtures.tag_world import make_file
from fixtures.tag_world import make_tag
from fixtures.tag_world import word

from app.core.config import settings
from app.models.tag import Tag


def _held_file(db, owner):
    media_file = make_file(db, owner)
    media_file.legal_hold = True
    db.commit()
    return media_file


def _tag_count(db) -> int:
    db.expire_all()
    count: int = db.query(Tag).count()
    return count


def test_attach_to_a_held_file_is_refused_before_the_body_is_read(
    client, db_session, normal_user, user_token_headers
):
    held = _held_file(db_session, normal_user)
    before = _tag_count(db_session)

    response = client.post(f"/api/tags/files/{held.uuid}/tags", headers=user_token_headers, json={})

    assert response.status_code == 409, response.text
    assert _tag_count(db_session) == before


def test_attach_of_a_new_name_to_a_held_file_creates_no_tag(
    client, db_session, normal_user, user_token_headers
):
    held = _held_file(db_session, normal_user)
    before = _tag_count(db_session)

    response = client.post(
        f"/api/tags/files/{held.uuid}/tags", headers=user_token_headers, json={"name": word("new")}
    )

    assert response.status_code == 409, response.text
    assert _tag_count(db_session) == before


def test_detach_from_a_held_file_is_refused_before_the_name_is_looked_up(
    client, db_session, normal_user, user_token_headers
):
    held = _held_file(db_session, normal_user)

    response = client.delete(
        f"/api/tags/files/{held.uuid}/tags/{word('absent')}", headers=user_token_headers
    )

    assert response.status_code == 409, response.text


class _Cache:
    def __init__(self) -> None:
        self.gets: list[str] = []
        self.sets: list[str] = []

    def get(self, key):
        self.gets.append(key)

    def set(self, key, value, ttl=None):
        self.sets.append(key)
        return True


def test_a_support_grant_neither_reads_nor_writes_the_list_cache(support_world, monkeypatch):
    from app.services.system.redis_cache_service import redis_cache

    w = support_world
    cache = _Cache()
    monkeypatch.setattr(redis_cache, "get", cache.get)
    monkeypatch.setattr(redis_cache, "set", cache.set)
    monkeypatch.setattr(settings, "READ_CACHE_ENABLED", True)
    make_tag(w.db, word("sg-cache"), user_id=w.owner.id)

    plain = w.client.get("/api/tags", headers=w.owner_headers)
    assert plain.status_code == 200, plain.text
    assert len(cache.gets) == 1, "the control: an ordinary caller does use the cache"
    cache.gets.clear()
    cache.sets.clear()

    grant = w.request(subject_user_uuid=str(w.owner.uuid))
    w.client.post(
        f"/api/users/me/support-access/{grant['uuid']}/approve", headers=w.owner_headers, json={}
    )
    granted = w.client.get("/api/tags", headers=w.with_grant(grant["uuid"]))

    assert granted.status_code == 200, granted.text
    assert cache.gets == [] and cache.sets == []


def test_unused_rows_carry_ownership_and_write_rights(
    client, db_session, normal_user, user_token_headers
):
    mine = make_tag(db_session, word("unused-mine"), user_id=normal_user.id)
    system = make_tag(db_session, word("unused-system"), user_id=None)

    response = client.get("/api/tags/unused", headers=user_token_headers)

    assert response.status_code == 200, response.text
    rows = {row["uuid"]: row for row in response.json()}
    assert (rows[str(mine.uuid)]["ownership"], rows[str(mine.uuid)]["can_write"]) == (
        "mine",
        True,
    )
    assert (rows[str(system.uuid)]["ownership"], rows[str(system.uuid)]["can_write"]) == (
        "system",
        False,
    )


def test_for_files_gates_a_repeated_uuid_once(
    client, db_session, normal_user, user_token_headers, monkeypatch
):
    from app.api.endpoints.tags import discovery

    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, make_tag(db_session, word("gate"), user_id=normal_user.id))
    real = discovery.get_file_by_uuid_with_permission
    calls: list[str] = []

    def counting(*args, **kwargs):
        calls.append(str(args[1]))
        return real(*args, **kwargs)

    monkeypatch.setattr(discovery, "get_file_by_uuid_with_permission", counting)

    response = client.get(
        "/api/tags/for-files",
        headers=user_token_headers,
        params=[("file_uuids", str(media_file.uuid))] * 3,
    )

    assert response.status_code == 200, response.text
    assert len(calls) == 1


@pytest.mark.parametrize("scope", ["mine", "system", "shared_with_me"])
def test_unknown_scope_values_are_validated_by_the_route(client, user_token_headers, scope):
    assert (
        client.get("/api/tags", headers=user_token_headers, params={"scope": scope}).status_code
        == 200
    )
    assert (
        client.get("/api/tags", headers=user_token_headers, params={"scope": "nope"}).status_code
        == 422
    )
