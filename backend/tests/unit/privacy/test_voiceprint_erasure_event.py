"""Erasing a voiceprint tells the engines at once (issue #69).

Each erasure path that removes profile documents publishes after the store write: a profile id
gets exactly one ``delete``, a query that cannot name its profiles gets one ``scope_changed``.
No Redis or OpenSearch: both are recorders sharing one journal so the order is checked.
"""

from __future__ import annotations

import json
import uuid as uuid_pkg

import pytest

from app.services import opensearch_service as os_service
from app.services.live import voiceprint_events as events
from app.services.opensearch_service import speaker_maintenance
from app.services.privacy import gdpr_voiceprint_erasure as erasure
from app.services.privacy import opensearch_erasure

pytestmark = pytest.mark.unit

PROFILE = str(uuid_pkg.uuid4())
SPEAKER = str(uuid_pkg.uuid4())


class _Redis:
    def __init__(self, journal: list[str]) -> None:
        self.journal = journal
        self.events: list[dict] = []

    def publish(self, channel: str, payload: str) -> int:
        self.journal.append("publish")
        self.events.append(json.loads(payload))
        return 1


class _Indices:
    def exists(self, index: str) -> bool:
        return True


class _OpenSearch:
    def __init__(self, journal: list[str], deleted: int = 3) -> None:
        self.journal = journal
        self.deleted = deleted
        self.indices = _Indices()

    def delete_by_query(self, **kwargs) -> dict:
        self.journal.append("os-delete")
        return {"deleted": self.deleted, "failures": []}


@pytest.fixture
def journal() -> list[str]:
    return []


@pytest.fixture
def redis(monkeypatch, journal) -> _Redis:
    fake = _Redis(journal)
    monkeypatch.setattr(events, "get_request_redis", lambda: fake)
    return fake


@pytest.fixture
def opensearch(monkeypatch, journal) -> _OpenSearch:
    fake = _OpenSearch(journal)
    monkeypatch.setattr(os_service, "opensearch_client", fake)
    monkeypatch.setattr(speaker_maintenance, "speaker_embedding_indices", lambda: ["speakers_v5"])
    return fake


def test_erasing_profile_documents_publishes_one_delete_per_profile_after_the_write(
    monkeypatch, redis, journal
):
    monkeypatch.setattr(
        opensearch_erasure,
        "_erase_speaker_family_docs",
        lambda *args, **kwargs: journal.append("os-delete"),
    )

    opensearch_erasure._erase_profile_docs([PROFILE], lambda stage, error: None)

    assert journal == ["os-delete", "publish"]
    assert [(e["op"], e["profile_uuid"]) for e in redis.events] == [("delete", PROFILE)]


def test_purging_by_ids_publishes_a_delete_for_each_profile_and_ignores_other_kinds(
    redis, opensearch, journal
):
    erasure.delete_speaker_docs_by_ids([f"profile_{PROFILE}", SPEAKER, f"cluster_{SPEAKER}"])

    deletes = [e for e in redis.events if e["op"] == "delete"]
    assert [e["profile_uuid"] for e in deletes] == [PROFILE]
    assert journal.index("os-delete") < journal.index("publish")


def test_a_query_that_deletes_documents_tells_every_engine_to_revalidate_after_the_write(
    redis, opensearch, journal
):
    erasure.delete_speaker_docs_by_query({"query": {"match_all": {}}})

    assert [e["op"] for e in redis.events] == ["scope_changed"]
    assert (redis.events[0]["owner"], redis.events[0]["org"]) == (None, None)
    assert journal == ["os-delete", "publish"]


def test_a_query_that_deleted_nothing_publishes_nothing(redis, opensearch):
    opensearch.deleted = 0

    erasure.delete_speaker_docs_by_query({"query": {"match_all": {}}})

    assert redis.events == []


def test_the_profile_delete_publish_never_fails_the_erasure(monkeypatch, journal):
    from redis.exceptions import RedisError

    class _Down:
        def publish(self, *args) -> int:
            raise RedisError("down")

    monkeypatch.setattr(events, "get_request_redis", lambda: _Down())
    monkeypatch.setattr(
        opensearch_erasure, "_erase_speaker_family_docs", lambda *a, **k: journal.append("done")
    )

    opensearch_erasure._erase_profile_docs([PROFILE], lambda stage, error: None)

    assert journal == ["done"]
