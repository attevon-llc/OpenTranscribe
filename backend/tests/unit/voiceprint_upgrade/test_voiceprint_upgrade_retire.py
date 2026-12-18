"""A v5 written under an older voiceprint identity is handed to the upgrade as a legacy source.

FU-25 changed the embedding recipe (``+real-frame-cmn``), so vectors stored before it belong to
another space. ``retire.retire_stale_v5`` copies such a v5 to ``speakers_v5_retired`` (the clone
API, write-blocked source), empties v5 and records the pin in its ``_meta``; boot detection then
starts the existing upgrade from the copy. The OpenSearch client is a recording fake.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.core.embedding_models import SPEAKER_EMBEDDING_MODEL
from app.core.embedding_models import get_speaker_index_v5
from app.core.embedding_models import get_speaker_index_v5_retired
from app.services.voiceprint_upgrade import retire
from app.services.voiceprint_upgrade import source_index

pytestmark = pytest.mark.unit

V5 = get_speaker_index_v5()
RETIRED = get_speaker_index_v5_retired()
OLD = "avencera/speakrs-models@67f963b6a1d94fcd4678948237b3cc8bd69bf1d8"


class _Indices:
    def __init__(self, cluster: _Cluster) -> None:
        self.cluster = cluster

    def exists(self, index: str) -> bool:
        return index in self.cluster.present

    def get_mapping(self, index: str) -> dict[str, Any]:
        return {index: {"mappings": {"_meta": dict(self.cluster.meta)}}}

    def put_settings(self, index: str, body: dict[str, Any]) -> None:
        self.cluster.calls.append(("settings", index, body["index.blocks.write"]))

    def clone(self, index: str, target: str, body: dict[str, Any]) -> None:
        if self.cluster.clone_fails:
            raise RuntimeError("clone refused")
        self.cluster.calls.append(("clone", index, target))
        self.cluster.present.add(target)


class _Cluster:
    """v5 with a ``_meta`` revision; records every write in order."""

    def __init__(self, revision: str | None) -> None:
        self.present = {V5}
        self.meta: dict[str, Any] = {"model_revision": revision} if revision else {}
        self.calls: list[tuple[Any, ...]] = []
        self.meta_updates: list[dict[str, Any]] = []
        self.clone_fails = False
        self.indices = _Indices(self)

    def delete_by_query(self, index: str, body: dict[str, Any], **kw: Any) -> None:
        assert body == {"query": {"match_all": {}}} and kw["refresh"] is True
        self.calls.append(("empty", index))


@pytest.fixture
def cluster(monkeypatch) -> _Cluster:
    fake = _Cluster(OLD)
    monkeypatch.setattr(source_index, "client", lambda: fake)
    monkeypatch.setattr(retire, "update_speaker_index_meta", fake.meta_updates.append)
    return fake


def test_a_v5_of_an_older_identity_is_copied_emptied_and_repinned(cluster):
    assert retire.retire_stale_v5() == RETIRED
    assert cluster.calls == [
        ("settings", V5, True),
        ("clone", V5, RETIRED),
        ("settings", V5, None),
        ("settings", RETIRED, None),
        ("empty", V5),
    ]
    [meta] = cluster.meta_updates
    assert meta["model_revision"] == SPEAKER_EMBEDDING_MODEL.model_revision
    assert meta["migrated_from"] == RETIRED and meta["retired_revision"] == OLD


def test_the_pin_carries_the_voiceprint_recipe():
    """The old identity (no recipe) is not the pin, so an index written before FU-25 retires."""
    assert SPEAKER_EMBEDDING_MODEL.model_revision != OLD
    assert str(SPEAKER_EMBEDDING_MODEL.model_revision).startswith(f"{OLD}+")


@pytest.mark.parametrize("revision", [None, SPEAKER_EMBEDDING_MODEL.model_revision])
def test_a_v5_at_the_pin_or_without_a_revision_is_left_alone(cluster, revision):
    cluster.meta = {"model_revision": revision} if revision else {}
    assert retire.retire_stale_v5() is None
    assert cluster.calls == [] and cluster.meta_updates == []


def test_no_v5_means_nothing_to_retire(cluster):
    cluster.present.clear()
    assert retire.retire_stale_v5() is None
    assert cluster.calls == []


def test_an_existing_copy_is_kept_and_the_retirement_resumes(cluster):
    """A crash after the clone: the next boot empties and re-pins v5 without cloning again."""
    cluster.present.add(RETIRED)
    assert retire.retire_stale_v5() == RETIRED
    assert cluster.calls == [("empty", V5)]
    assert cluster.meta_updates[0]["migrated_from"] == RETIRED


def test_a_failed_clone_unblocks_v5_and_deletes_nothing(cluster):
    cluster.clone_fails = True
    with pytest.raises(RuntimeError):
        retire.retire_stale_v5()
    assert cluster.calls == [("settings", V5, True), ("settings", V5, None)]
    assert cluster.meta_updates == []
