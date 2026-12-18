"""No transaction is open while the upgrade calls the engine, OpenSearch or object storage.

Every phase opens its sessions through ``services/voiceprint_upgrade/_db``, swapped here for the
depth-tracking ``ScopeTracker``; every slow stub reports the depth it ran at. A whole run (prepare
to complete) must record each slow call at depth 0 and open at least two scopes per step.

``reconcile_speaker_impact`` is the documented exception: the one aggregate rebuild takes the
session it reads with and commits before its OpenSearch work (``speaker_cleanup``), so it is
called inside a scope by design and is not a slow stub here.
"""

from __future__ import annotations

import pytest

from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit

_SLOW = ("engine.", "opensearch.", "minio.")


def test_a_whole_run_holds_no_session_across_slow_work(monkeypatch, db_session, normal_user):
    world = install(monkeypatch, db_session, normal_user.id)
    fakes = install_identity_fakes(world, monkeypatch)
    pat = world.profile("Pat")
    f = world.file()
    _, machine_uuid = world.speaker(
        f, display_name="Pat", profile_id=pat, identity_source="voiceprint"
    )
    world.speaker(f)
    fakes.knn[machine_uuid] = [{"profile_id": pat, "similarity": 0.9}]
    run = world.run()
    steps = drive(world, run)

    slow = [
        (label, depth) for label, depth in world.tracker.observations if label.startswith(_SLOW)
    ]
    labels = {label for label, _ in slow}
    assert {"engine.embed", "minio.stat", "opensearch.bulk_write", "opensearch.mget"} <= labels
    assert [entry for entry in slow if entry[1] != 0] == [], "slow work ran inside a session"
    assert world.reload(run).state == "complete"
    assert world.tracker.opened >= 2 * len(steps), "a step must read and write in separate scopes"
