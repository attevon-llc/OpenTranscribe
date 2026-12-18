"""Re-cluster leaves the identity of a speaker on a legally held file as it is (no database).

A legal hold freezes a file's content, and every background write skips a frozen file
(``hold_guard``). Re-cluster wrote speaker identity in two places without asking: Phase 2.5
joins a singleton to a matching profile cluster, which links the profile and takes its name
(``join_cluster_identity``), and Phase 1 unlinks a speaker still linked to a profile it was
unassigned from. Both now skip a speaker whose file is held; the speaker on the free file in
the same pass is still handled, so a pass that skipped everything cannot pass these tests.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast
from unittest.mock import MagicMock

import pytest

from app.services.clustering import recluster_profiles
from app.services.speakers.speaker_cleanup import SpeakerImpact

pytestmark = pytest.mark.unit

FREE_FILE, HELD_FILE = 10, 20


def _query_results(*results: list[Any]) -> MagicMock:
    """A session whose successive ``query(...).filter(...).all()`` calls return ``results``."""
    db = MagicMock()
    queries = []
    for rows in results:
        q = MagicMock()
        q.filter.return_value.all.return_value = rows
        queries.append(q)
    db.query.side_effect = queries
    return db


def test_phase_2_5_does_not_offer_a_held_files_singleton_to_a_profile_cluster(monkeypatch):
    free = SimpleNamespace(id=1, media_file_id=FREE_FILE)
    held = SimpleNamespace(id=2, media_file_id=HELD_FILE)
    db = _query_results([free, held], [(FREE_FILE, None), (HELD_FILE, None)])
    offered: list[int] = []

    def offer(_self: Any, spk: Any, *_a: Any) -> bool:
        offered.append(int(spk.id))
        return True

    monkeypatch.setattr(recluster_profiles, "_profile_cluster_map", lambda *_a: {"c": object()})
    monkeypatch.setattr(recluster_profiles, "hold_states", lambda _db, ids: {HELD_FILE: "held"})
    monkeypatch.setattr(recluster_profiles, "_join_first_matching_profile_cluster", offer)
    service = SimpleNamespace(db=db)

    joined = recluster_profiles.match_singletons_to_profile_clusters(
        cast(Any, service), 5, set(), 0.75, [1, 2], {}, {1: [1.0], 2: [1.0]}
    )

    assert offered == [1]
    assert joined == 1


def test_phase_1_keeps_a_held_speakers_stale_profile_link(monkeypatch):
    free = SimpleNamespace(id=1, media_file_id=FREE_FILE, profile_id=7)
    held = SimpleNamespace(id=2, media_file_id=HELD_FILE, profile_id=7)
    unlinked: list[int] = []

    def unlink(_db: Any, speakers: list[Any], _pid: int, _t: Any, user_id: Any) -> set[int]:
        unlinked.extend(int(sp.id) for sp in speakers)
        return {int(sp.id) for sp in speakers}

    monkeypatch.setattr(
        recluster_profiles, "blacklisted_profile_ids", lambda _db, ids: {1: {7}, 2: {7}}
    )
    monkeypatch.setattr(recluster_profiles, "hold_states", lambda _db, ids: {HELD_FILE: "held"})
    monkeypatch.setattr(recluster_profiles, "unlink_from_profile", unlink)
    service = SimpleNamespace(db=MagicMock(), _assigned=SpeakerImpact(), _rename_tracker=None)

    recluster_profiles._unlink_stale_profile_links(cast(Any, service), cast(Any, [free, held]))

    assert unlinked == [1]
    assert service._assigned.relabel_speaker_ids == {1}
