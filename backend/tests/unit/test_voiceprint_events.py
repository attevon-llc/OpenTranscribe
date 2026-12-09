"""The ``voiceprint_changes`` events and the writers that publish them (issue #69).

No Redis, database or OpenSearch: the Redis client records what is published, the id lookups are
replaced, and the OpenSearch client is a recorder that can be told to fail.
"""

from __future__ import annotations

import json
import uuid as uuid_pkg

import pytest
from opensearchpy.exceptions import NotFoundError
from redis.exceptions import RedisError

from app.services.live import voiceprint_events as events
from app.services.opensearch_service import client as os_client
from app.services.opensearch_service import profiles

pytestmark = pytest.mark.unit

PROFILE = str(uuid_pkg.uuid4())
USER_UUID = str(uuid_pkg.uuid4())
ORG_UUID = str(uuid_pkg.uuid4())


class _Redis:
    def __init__(self, journal: list[str]) -> None:
        self.journal = journal
        self.sent: list[tuple[str, dict]] = []
        self.fail = False

    def publish(self, channel: str, payload: str) -> int:
        self.journal.append("publish")
        if self.fail:
            raise RedisError("down")
        self.sent.append((channel, json.loads(payload)))
        return 1


class _OpenSearch:
    """Records writes; ``fail`` makes the write raise like a cluster that refused it."""

    def __init__(self, journal: list[str]) -> None:
        self.journal = journal
        self.fail_index = False
        self.missing = False

    def index(self, **kwargs):
        if self.fail_index:
            from opensearchpy.exceptions import ConnectionError as OsConnectionError

            raise OsConnectionError("N/A", "down", Exception("down"))
        self.journal.append("os-index")

    def delete(self, **kwargs):
        if self.missing:
            raise NotFoundError(404, "not_found", {})
        self.journal.append("os-delete")


@pytest.fixture
def journal() -> list[str]:
    return []


@pytest.fixture
def redis(monkeypatch, journal):
    fake = _Redis(journal)
    monkeypatch.setattr(events, "get_request_redis", lambda: fake)
    monkeypatch.setattr(events, "engine_secret", lambda: "secret")
    monkeypatch.setattr(events, "_user_uuid", lambda user_id: USER_UUID)
    monkeypatch.setattr(events, "_org_uuid", lambda org_id: ORG_UUID)
    return fake


@pytest.fixture
def opensearch(monkeypatch, redis, journal):
    fake = _OpenSearch(journal)
    monkeypatch.setattr(os_client, "opensearch_client", fake)
    monkeypatch.setattr(profiles, "ensure_indices_exist", lambda: None)
    monkeypatch.setattr(profiles, "assert_voiceprint_write_allowed", lambda *a, **k: True)
    monkeypatch.setattr(profiles, "assert_profile_embedding_allowed", lambda *a, **k: True)
    monkeypatch.setattr(profiles.speaker_space, "refuses", lambda *a, **k: False)
    monkeypatch.setattr(profiles, "_safe_index_exists", lambda name: False)
    return fake


def _store(**kwargs):
    return profiles.store_profile_embedding(1, PROFILE, "Name", [0.1] * 256, 2, user_id=7, **kwargs)


def test_an_upsert_names_the_owner_and_org_by_hmac_and_carries_no_vector(redis):
    assert events.publish_profile_upsert(PROFILE, user_id=7, organization_id=3)

    channel, event = redis.sent[0]
    assert channel == "voiceprint_changes"
    assert event["op"] == "upsert" and event["profile_uuid"] == PROFILE and event["v"] == 1
    assert event["owner"] == events.hmac_of(USER_UUID) and len(event["owner"]) == 32
    assert event["org"] == events.hmac_of(ORG_UUID)
    assert USER_UUID not in json.dumps(event) and ORG_UUID not in json.dumps(event)
    assert set(event) == {"v", "op", "profile_uuid", "owner", "org", "published_unix_us"}
    assert event["published_unix_us"] > 1_700_000_000_000_000


def test_a_personal_profile_has_no_org(redis):
    events.publish_profile_upsert(PROFILE, user_id=7, organization_id=None)

    assert redis.sent[0][1]["org"] is None


def test_the_owner_hmac_equals_the_token_fairness_claim(redis):
    from app.engine_client.request_builder import fairness_key

    events.publish_profile_upsert(PROFILE, user_id=7, organization_id=None)

    assert redis.sent[0][1]["owner"] == fairness_key("secret", USER_UUID).hex()


def test_a_delete_names_nobody(redis):
    events.publish_profile_deletes([PROFILE])

    event = redis.sent[0][1]
    assert (event["op"], event["owner"], event["org"]) == ("delete", None, None)


def test_scope_changed_names_who_changed_and_everyone_when_nobody_is_named(redis):
    events.publish_scope_changed(user_uuid=USER_UUID)
    events.publish_scope_changed()

    first, second = (e for _, e in redis.sent)
    assert first["op"] == "scope_changed" and first["profile_uuid"] is None
    assert first["owner"] == events.hmac_of(USER_UUID) and first["org"] is None
    assert (second["owner"], second["org"]) == (None, None)


def test_a_publish_that_cannot_reach_redis_returns_false_and_never_raises(redis):
    redis.fail = True

    assert events.publish_profile_upsert(PROFILE, user_id=7, organization_id=None) is False
    assert events.publish_profile_deletes([PROFILE]) is False
    assert events.publish_scope_changed() is False


def test_publishing_nothing_is_success(redis):
    assert events.publish_profile_deletes([]) is True
    assert redis.sent == []


def test_a_stored_profile_publishes_one_upsert_after_the_write(opensearch, redis):
    assert _store(organization_id=3)

    assert opensearch.journal == ["os-index", "publish"]
    assert [e["op"] for _, e in redis.sent] == ["upsert"]


def test_a_refused_or_failed_write_publishes_nothing(opensearch, redis):
    opensearch.fail_index = True

    assert _store() is False

    assert redis.sent == []


def test_a_removed_profile_publishes_exactly_one_delete_after_the_write(opensearch, redis):
    assert profiles.remove_profile_embedding(PROFILE)

    assert opensearch.journal[:2] == ["os-delete", "publish"]
    assert [e["op"] for _, e in redis.sent] == ["delete"]
    assert redis.sent[0][1]["profile_uuid"] == PROFILE


def test_removing_a_profile_that_has_no_document_still_withdraws_it_from_engines(opensearch, redis):
    """A profile whose document was already gone may still be in an engine's loaded index."""
    opensearch.missing = True

    profiles.remove_profile_embedding(PROFILE)

    assert [e["op"] for _, e in redis.sent] == ["delete"]
