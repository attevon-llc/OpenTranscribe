"""Re-cluster All stands down while a voiceprint upgrade runs.

While a voiceprint upgrade run is open, ``speakers_v5`` holds only the profiles migrated so far,
and Re-cluster All would dissolve every cluster whose members are not migrated yet. It stands
down on the one predicate ``control.upgrade_in_progress``; profile sync, the orphan sweep and
retention keep running (plan §7.3 item 4).
"""

from __future__ import annotations

import pytest
from fastapi import status

from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.control import UPGRADE_RUNNING_CODE
from app.services.voiceprint_upgrade.vocab import LegacyKind
from tests.unit.support._session_lifetime_trackers import ScopeTracker

pytestmark = pytest.mark.unit

RECLUSTER = "/api/speaker-clusters/recluster"


@pytest.fixture
def open_run(db_session):
    run, created = repo.create_run_if_absent(db_session, LegacyKind.V4, "speakers_v4")
    assert created
    db_session.commit()
    return run


def test_recluster_all_is_refused_with_409_while_a_run_is_open(
    open_run, client, user_token_headers, monkeypatch
):
    from app.tasks.clustering import speaker_clustering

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
    from app.tasks.clustering import speaker_clustering

    monkeypatch.setattr(speaker_clustering, "session_scope", ScopeTracker(db_session).scope)
    result = speaker_clustering.recluster_all_speakers.run(1)
    assert result == {"status": "skipped", "reason": "voiceprint_upgrade_running"}
