"""Maintenance that would misread a half-filled ``speakers_v5`` stands down while an upgrade runs.

While a voiceprint upgrade run is open, ``speakers_v5`` holds only the profiles migrated so far.
The consistency check would read every other speaker as missing and repair it with the legacy
extractor, and Re-cluster All would dissolve every cluster whose members are not migrated yet.
Both stand down on the one predicate ``control.upgrade_in_progress``; profile sync, the orphan
sweep and retention keep running (plan §7.3 item 4).
"""

from __future__ import annotations

import pytest
from fastapi import status

from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.control import UPGRADE_RUNNING_CODE
from app.services.voiceprint_upgrade.vocab import LegacyKind
from tests.unit._session_lifetime_trackers import ScopeTracker

pytestmark = pytest.mark.unit

RECLUSTER = "/api/speaker-clusters/recluster"


@pytest.fixture
def open_run(db_session):
    run, created = repo.create_run_if_absent(db_session, LegacyKind.V4, "speakers_v4")
    assert created
    db_session.commit()
    return run


def _no_redis():
    raise AssertionError("a guarded job must stand down before it touches Redis")


def test_the_consistency_check_skips_while_a_run_is_open(open_run, db_session, monkeypatch):
    from app.tasks import speaker_embedding_consistency as task_mod

    monkeypatch.setattr(task_mod, "session_scope", ScopeTracker(db_session).scope)
    monkeypatch.setattr(task_mod, "get_redis", _no_redis)
    result = task_mod.speaker_embedding_consistency_check_task.run(manual=True)
    assert result == {"status": "skipped", "reason": "voiceprint_upgrade_running"}


def test_the_consistency_check_runs_when_no_run_is_open(db_session, monkeypatch):
    """Control: without a run the guard lets the check through (it reaches Redis)."""
    from app.tasks import speaker_embedding_consistency as task_mod

    monkeypatch.setattr(task_mod, "session_scope", ScopeTracker(db_session).scope)
    monkeypatch.setattr(task_mod, "get_redis", _no_redis)
    with pytest.raises(AssertionError, match="before it touches Redis"):
        task_mod.speaker_embedding_consistency_check_task.run(manual=True)


def test_recluster_all_is_refused_with_409_while_a_run_is_open(
    open_run, client, user_token_headers, monkeypatch
):
    from app.tasks import speaker_clustering

    published: list[object] = []
    monkeypatch.setattr(
        speaker_clustering.recluster_all_speakers,
        "apply_async",
        lambda *a, **kw: published.append(kw),
    )
    response = client.post(RECLUSTER, headers=user_token_headers, json={})
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"]["code"] == UPGRADE_RUNNING_CODE
    assert published == []


def test_a_recluster_queued_before_the_run_opened_skips(open_run, db_session, monkeypatch):
    from app.tasks import speaker_clustering

    monkeypatch.setattr(speaker_clustering, "session_scope", ScopeTracker(db_session).scope)
    result = speaker_clustering.recluster_all_speakers.run(1)
    assert result == {"status": "skipped", "reason": "voiceprint_upgrade_running"}
