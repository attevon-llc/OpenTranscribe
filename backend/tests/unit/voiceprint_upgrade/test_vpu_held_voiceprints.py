"""Fail closed on legal holds: the finish step never destroys the only copy of a held voiceprint.

Open question O-2 is pending the owner, so a held file's voiceprint is preserved like content:
while a held speaker or profile has a legacy document and no ``speakers_v5`` copy, verify and
finish pause the run (``held_voiceprints_unmigrated``) and delete nothing. Releasing the hold lets
the run finish. A held profile's centroid is never erased by the strict rebuild.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services.voiceprint_upgrade import rebuild
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.vocab import RunState
from tests.unit.support._vpu_fakes import SOURCE
from tests.unit.support._vpu_fakes import V5
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


def _hold(db, file_id: int, held: bool) -> None:
    db.execute(
        text("UPDATE media_file SET legal_hold = :h WHERE id = :f"), {"h": held, "f": file_id}
    )


def test_a_held_low_quality_voice_blocks_finish_until_the_hold_is_released(
    monkeypatch, db_session, normal_user
):
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    held_file = world.file()
    sid, suuid = world.speaker(held_file)
    world.engine.quality[suuid] = 0.10  # below the floor: reviewed, never written to v5
    _hold(db_session, held_file, True)
    run = world.run()
    drive(world, run)

    paused = world.reload(run)
    assert (paused.state, paused.pause_reason) == ("paused", "held_voiceprints_unmigrated")
    assert SOURCE in world.os.docs and suuid in world.os.docs[SOURCE], "the only copy was deleted"
    event, payload = world.notified[-1]
    assert event == "voiceprint_upgrade_paused"
    assert payload["held_speakers_unmigrated"] == 1 and payload["speaker_uuids"] == [suuid]

    _hold(db_session, held_file, False)
    repo.set_run_state(db_session, run.id, RunState.RUNNING, expect=[RunState.PAUSED])
    drive(world, run)
    assert world.reload(run).state == "complete" and SOURCE not in world.os.docs


def test_a_held_profiles_centroid_is_never_given_to_the_erasing_rebuild(
    monkeypatch, db_session, normal_user
):
    world = install(monkeypatch, db_session, normal_user.id)
    fakes = install_identity_fakes(world, monkeypatch)
    pat, free = world.profile("Pat"), world.profile("Free")
    held_file, open_file = world.file(), world.file()
    world.speaker(held_file, display_name="Pat", profile_id=pat, identity_source="human")
    world.speaker(open_file, display_name="Free", profile_id=free, identity_source="human")
    _hold(db_session, held_file, True)
    gentle: list[tuple[int, bool]] = []

    def update(db, profile_id: int, *, strict: bool = False) -> bool:
        gentle.append((profile_id, strict))
        return True

    monkeypatch.setattr(
        rebuild.ProfileEmbeddingService, "update_profile_embedding", staticmethod(update)
    )
    run = world.run()
    drive(world, run, until="rebuild_clusters")

    strict_rebuilt = {p for impact in fakes.reconciled for p in impact.profile_ids}
    assert pat not in strict_rebuilt, "a held profile reached the rebuild that erases"
    assert free in strict_rebuilt
    assert gentle and all(pid == pat and strict is False for pid, strict in gentle)
    assert V5 in world.os.docs


def _cluster_of(db, speaker_id: int, user_id: int) -> str:
    """A cluster with ``speaker_id`` as its member; returns its uuid."""
    cid, cuuid = db.execute(
        text(
            "INSERT INTO speaker_cluster (uuid, user_id, label, member_count) "
            "VALUES (gen_random_uuid(), :u, 'held cluster', 1) RETURNING id, uuid"
        ),
        {"u": user_id},
    ).one()
    db.execute(
        text(
            "INSERT INTO speaker_cluster_member (uuid, cluster_id, speaker_id) "
            "VALUES (gen_random_uuid(), :c, :s)"
        ),
        {"c": cid, "s": speaker_id},
    )
    return str(cuuid)


def test_a_held_cluster_centroid_with_no_v5_copy_blocks_finish(
    monkeypatch, db_session, normal_user
):
    """Erasure keeps a held cluster's centroid (``capture_queries.held_voices``); finish must too.

    The speaker itself migrates; only the cluster centroid is left with its legacy copy alone.
    """
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    held_file = world.file()
    sid, _ = world.speaker(held_file)
    cuuid = _cluster_of(db_session, sid, normal_user.id)
    world.os.docs[SOURCE][f"cluster_{cuuid}"] = {"document_type": "cluster"}
    _hold(db_session, held_file, True)
    run = world.run()
    drive(world, run)

    paused = world.reload(run)
    assert (paused.state, paused.pause_reason) == ("paused", "held_voiceprints_unmigrated")
    assert f"cluster_{cuuid}" in world.os.docs[SOURCE], "the only centroid copy was deleted"
    _, payload = world.notified[-1]
    assert payload["held_clusters_unmigrated"] == 1 and payload["cluster_uuids"] == [cuuid]
    assert payload["held_speakers_unmigrated"] == 0

    _hold(db_session, held_file, False)
    repo.set_run_state(db_session, run.id, RunState.RUNNING, expect=[RunState.PAUSED])
    drive(world, run)
    assert world.reload(run).state == "complete" and SOURCE not in world.os.docs
