"""PENDING WAVE: the speaker-index bootstrap against a real OpenSearch (Wave E, LE-A).

The same two scenarios as ``tests/unit/opensearch_service/test_speaker_bootstrap_v5.py``, on the real alias API: a
fresh cluster ends with ``speakers_v5`` and the alias on it and no legacy index, and a cluster with
a populated ``speakers_v4`` behind the alias ends with the alias moved in one request, v5 empty,
``_meta.migrated_from == "speakers_v4"`` and the legacy documents untouched. Throwaway names
under ``OPENSEARCH_SPEAKER_INDEX``; nothing touches the real ``speakers`` indices.

Docs: https://docs.opensearch.org/latest/api-reference/alias/aliases-api/ (atomic ``_aliases``),
https://docs.opensearch.org/latest/api-reference/index-apis/create-index/ (``mappings._meta``).
"""

from __future__ import annotations

import os
import uuid as uuid_pkg

import pytest

from app.core.config import settings
from app.core.embedding_models import get_speaker_index
from app.core.embedding_models import get_speaker_index_v4
from app.core.embedding_models import get_speaker_index_v5
from app.services.opensearch_service import client as _client
from app.services.opensearch_service import indices
from app.services.opensearch_service.indices import _ensure_versioned_speaker_index
from tests.fixtures.opensearch_test_index import delete_test_index

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.xdist_group("opensearch_speaker_indices"),
    pytest.mark.skipif(_OPENSEARCH_ABSENT, reason="No OpenSearch reachable (SKIP_OPENSEARCH)."),
]


@pytest.fixture
def world(monkeypatch):
    client = _client.opensearch_client
    assert client is not None, "SKIP_OPENSEARCH said a cluster was reachable but it is not"
    monkeypatch.setattr(
        settings, "OPENSEARCH_SPEAKER_INDEX", f"test_speakers_boot_{uuid_pkg.uuid4().hex[:10]}"
    )
    monkeypatch.setattr(
        settings, "OPENSEARCH_TRANSCRIPT_INDEX", f"{get_speaker_index()}_transcripts"
    )
    monkeypatch.setattr(indices, "_availability_mapping_checked", set())
    monkeypatch.setattr(indices, "_tenant_mapping_checked", set())
    names = [get_speaker_index_v4(), get_speaker_index_v5(), settings.OPENSEARCH_TRANSCRIPT_INDEX]
    try:
        yield client
    finally:
        for name in names:
            delete_test_index(client, name)


def test_a_fresh_cluster_gets_v5_and_the_alias_only(world):
    indices.ensure_indices_exist()

    v5, alias = get_speaker_index_v5(), get_speaker_index()
    assert list(world.indices.get_alias(name=alias)) == [v5]
    assert not world.indices.exists(index=get_speaker_index_v4())
    mapping = world.indices.get_mapping(index=v5)[v5]["mappings"]
    assert mapping["properties"]["embedding"]["dimension"] == 256
    assert mapping["_meta"]["migrated_from"] is None


def test_a_populated_v4_stays_readable_while_the_alias_moves_to_an_empty_v5(world):
    v4, v5, alias = get_speaker_index_v4(), get_speaker_index_v5(), get_speaker_index()
    try:
        _ensure_versioned_speaker_index(v4, 256)
        world.indices.put_alias(index=v4, name=alias)
        world.index(
            index=v4,
            id="s1",
            body={"document_type": "speaker", "embedding": [0.1] * 256},
            refresh=True,
        )

        indices.ensure_indices_exist()
        indices.ensure_indices_exist()  # a second boot changes nothing

        assert list(world.indices.get_alias(name=alias)) == [v5]
        assert world.indices.get_mapping(index=v5)[v5]["mappings"]["_meta"]["migrated_from"] == v4
        assert world.count(index=v4)["count"] == 1
        assert world.count(index=v5)["count"] == 0
    finally:
        delete_test_index(world, v4)
