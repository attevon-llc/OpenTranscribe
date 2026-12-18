"""Re-cluster's clear step must not erase centroids before the pass commits (no database).

``_clear_old_clusters`` deleted every old cluster's centroid from OpenSearch while the row
deletes were only flushed. When a later step failed, the rollback brought the rows back
without their centroids (upload-time kNN could no longer find them), and a failed delete was
logged and dropped, leaving a voice average with no row. The old clusters' UUIDs now ride in
the pending ``SpeakerImpact`` and are erased (and verified) by ``speaker_cleanup`` after the
commit; the failure path discards the impact, so a rolled-back pass erases nothing.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast
from unittest.mock import MagicMock

import pytest

from app.services.clustering import recluster
from app.services.speakers import speaker_cleanup
from app.services.speakers.speaker_cleanup import SpeakerImpact

pytestmark = pytest.mark.unit


def test_clear_records_old_centroids_for_after_the_commit(monkeypatch) -> None:
    from app.services.privacy import opensearch_erasure as ose

    erased: list[list[str]] = []
    monkeypatch.setattr(ose, "_erase_cluster_docs", lambda uuids, fail: erased.append(uuids))
    old = [SimpleNamespace(id=1, uuid="u-1"), SimpleNamespace(id=2, uuid="u-2")]
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = old
    service = SimpleNamespace(db=db, _assigned=SpeakerImpact())

    recluster._clear_old_clusters(cast(Any, service), 5, set())

    assert erased == [], "a centroid was erased before the pass committed"
    assert service._assigned.erase_cluster_uuids == {"u-1", "u-2"}
    assert [c.args[0] for c in db.delete.call_args_list] == old


def test_reconcile_erases_the_recorded_centroids_and_reports_a_failure(monkeypatch) -> None:
    """Only the erasure is replaced: with no owner, profile, file or relabel in the impact
    every other cleanup stage has nothing to do and returns before touching a store."""
    from app.services.privacy import opensearch_erasure as ose

    erased: list[list[str]] = []

    def eraser(uuids: list[str], fail) -> None:
        erased.append(uuids)
        if uuids:
            fail("clusters", "still present")

    monkeypatch.setattr(ose, "_erase_cluster_docs", eraser)
    impact = SpeakerImpact(erase_cluster_uuids={"u-2", "u-1"})

    assert not impact.is_empty()
    residual = speaker_cleanup.reconcile_speaker_impact(MagicMock(), impact)

    assert erased == [["u-1", "u-2"]]
    assert residual == [{"stage": "clusters", "error": "still present"}]


def test_merged_impacts_keep_both_erase_lists() -> None:
    merged = SpeakerImpact(erase_cluster_uuids={"a"}) | SpeakerImpact(erase_cluster_uuids={"b"})
    assert merged.erase_cluster_uuids == {"a", "b"}
