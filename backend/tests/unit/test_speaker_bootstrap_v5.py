"""The speaker-index bootstrap creates ``speakers_v5`` only, and the alias moves in one request.

Wave E (docs/design/v080_opt_waveE_plan.md section 1.1): a fresh install never creates the legacy
``speakers_v3`` / ``speakers_v4``; an upgraded install gets v5 beside its legacy index and the
``speakers`` alias moves to it atomically; and the v3 backup restore, which could resurrect erased
voiceprints, is gone. Against a stateful in-memory cluster, so the number of ``_aliases``
requests and the indices created are exact.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.core.embedding_models import get_speaker_index
from app.core.embedding_models import get_speaker_index_v3
from app.core.embedding_models import get_speaker_index_v3_backup
from app.core.embedding_models import get_speaker_index_v4
from app.services.opensearch_service import indices
from tests.fixtures.fake_opensearch_cluster import FakeCluster
from tests.fixtures.fake_opensearch_cluster import install

pytestmark = pytest.mark.unit

V5 = "speakers_v5"


@pytest.fixture
def cluster(monkeypatch):
    assert settings.OPENSEARCH_SPEAKER_INDEX == "speakers", (
        "the names below assume the default alias"
    )
    monkeypatch.setattr(settings, "OPENSEARCH_ENABLED", True)
    monkeypatch.setattr(indices, "_availability_mapping_checked", set())
    monkeypatch.setattr(indices, "_tenant_mapping_checked", set())
    return install(monkeypatch, FakeCluster())


def _speaker_indices(cluster: FakeCluster) -> set[str]:
    return {name for name in cluster.indices if name.startswith("speakers")}


def test_a_fresh_cluster_creates_only_v5_and_the_alias(cluster):
    indices.ensure_indices_exist()

    assert _speaker_indices(cluster) == {V5}
    assert cluster.bindings("speakers") == [V5]
    assert cluster.meta(V5)["migrated_from"] is None
    assert len(cluster.alias_requests) == 1, "the alias is added in one request"
    assert cluster.alias_requests[0]["actions"] == [{"add": {"index": V5, "alias": "speakers"}}]


def test_a_cluster_with_v4_behind_the_alias_moves_it_in_one_request(cluster):
    cluster.add_index(get_speaker_index_v4(), aliases=(get_speaker_index(),), docs=7)

    indices.ensure_indices_exist()

    assert cluster.meta(V5)["migrated_from"] == "speakers_v4"
    assert cluster.bindings("speakers") == [V5]
    assert len(cluster.alias_requests) == 1
    assert cluster.alias_requests[0]["actions"] == [
        {"remove": {"index": "speakers_v4", "alias": "speakers"}},
        {"add": {"index": V5, "alias": "speakers"}},
    ]
    assert "speakers_v4" in cluster.indices, "the legacy index is kept for the upgrade to read"
    assert cluster.count("speakers_v4")["count"] == 7

    creates, requests = list(cluster.creates), len(cluster.alias_requests)
    indices.ensure_indices_exist()
    assert cluster.creates == creates and len(cluster.alias_requests) == requests, "second boot"


def test_a_v3_install_records_v3_as_the_source(cluster):
    cluster.add_index(get_speaker_index_v3(), aliases=(get_speaker_index(),), docs=3)

    indices.ensure_indices_exist()

    assert cluster.meta(V5)["migrated_from"] == "speakers_v3"
    assert cluster.bindings("speakers") == [V5]


def test_bootstrap_never_writes_to_an_empty_v3_from_its_backup(cluster):
    """The restore re-imported erased voiceprints; nothing may copy the backup into v3 any more."""
    cluster.add_index(get_speaker_index_v3(), aliases=(get_speaker_index(),), docs=0)
    cluster.add_index(get_speaker_index_v3_backup(), docs=12)

    indices.ensure_indices_exist()

    assert cluster.reindexes == []
    assert cluster.count("speakers_v3")["count"] == 0


def test_a_racing_create_reads_the_winners_meta_and_still_moves_the_alias(cluster):
    cluster.add_index(get_speaker_index_v4(), aliases=(get_speaker_index(),), docs=1)

    def replica_wins(c: FakeCluster, index: str) -> None:
        if index == V5 and V5 not in c.indices:
            c.indices[V5] = {
                "body": {"mappings": {"_meta": {"migrated_from": "speakers_v4", "dim": 256}}},
                "aliases": set(),
            }

    cluster.on_create = replica_wins
    state = indices.ensure_speaker_index_v5()
    assert state is not None and state.created is False
    assert state.meta["migrated_from"] == "speakers_v4"

    assert indices.ensure_alias_on_v5() == "moved"
    assert cluster.bindings("speakers") == [V5]


def test_the_alias_is_left_alone_when_it_already_points_at_v5(cluster):
    indices.ensure_speaker_index_v5()
    assert indices.ensure_alias_on_v5() == "moved"
    assert indices.ensure_alias_on_v5() == "unchanged"
    assert len(cluster.alias_requests) == 1


def test_a_concrete_index_named_like_the_alias_is_never_touched(cluster):
    """A pre-0.3.3 install: the rename into an alias-based scheme is migrate_to_alias_based_indices'."""
    cluster.add_index("speakers", docs=5)
    indices.ensure_speaker_index_v5()

    assert indices.ensure_alias_on_v5() == "blocked"
    assert cluster.alias_requests == []
    assert cluster.count("speakers")["count"] == 5


def test_the_model_fingerprint_can_be_completed_later(cluster):
    indices.ensure_speaker_index_v5()
    assert cluster.meta(V5)["math"] is None

    merged = indices.update_speaker_index_meta({"math": "fp32", "engine_version": "0.8.0"})

    assert merged["math"] == "fp32" and merged["dim"] == 256, "existing keys survive the put"
    assert cluster.meta(V5)["engine_version"] == "0.8.0"
    assert cluster.mapping_puts[-1][1]["_meta"]["migrated_from"] is None
