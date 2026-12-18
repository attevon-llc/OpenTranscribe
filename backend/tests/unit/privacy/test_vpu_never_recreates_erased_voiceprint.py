"""R7: the voiceprint upgrade never re-creates a voiceprint that was erased (P1, P2, P3).

Real Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``), a fake OpenSearch holding the
legacy source and ``speakers_v5`` by concrete name, a fake engine. These are the tests the
privacy reviewer reads first.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services.privacy import policy
from app.services.privacy.policy import PrivacyCeiling
from tests.unit.support._vpu_fakes import SOURCE
from tests.unit.support._vpu_fakes import V5
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


@pytest.fixture
def world(monkeypatch, db_session, normal_user):
    built = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(built, monkeypatch)
    return built


def test_a_speaker_erased_between_scope_and_its_file_is_skipped_and_never_written(world):
    file_id = world.file()
    erased, erased_uuid = world.speaker(file_id)
    kept, kept_uuid = world.speaker(file_id)
    run = world.run()
    drive(world, run, until="embed_1")
    # The erasure lands after prepare scoped the speaker: its legacy document is gone.
    del world.os.docs[SOURCE][erased_uuid]
    drive(world, run, until="rebuild_clusters")

    items = world.items(run)
    assert items[erased] == ("skipped_privacy", "erased_since_scope")
    assert erased_uuid not in world.os.docs[V5], "an erased voiceprint was re-created"
    assert items[kept] == ("done", None) and kept_uuid in world.os.docs[V5]
    sent = [item.item_id for call in world.engine.calls for item in call.items]
    assert erased_uuid not in sent, "the erased speaker's audio was sent to the engine"


def test_an_erasure_racing_the_write_deletes_the_new_vector(world):
    file_id = world.file()
    speaker_id, speaker_uuid = world.speaker(file_id)
    run = world.run()
    drive(world, run, until="embed_1")
    # The erasure deletes the legacy document while the engine call is in flight: the bulk
    # write succeeds, and only the check after the write can see it.
    world.os.after_write.append(lambda: world.os.docs[SOURCE].pop(speaker_uuid, None))
    drive(world, run, until="rebuild_clusters")

    assert world.items(run)[speaker_id] == ("skipped_privacy", "erased_since_scope")
    assert speaker_uuid not in world.os.docs[V5], "the raced vector survived the check after write"


def test_a_file_whose_consent_is_declined_mid_run_is_skipped(world, db_session):
    file_id = world.file()
    speaker_id, speaker_uuid = world.speaker(file_id)
    run = world.run()
    drive(world, run, until="embed_1")
    db_session.execute(
        text("UPDATE media_file SET voiceprint_consent = 'declined' WHERE id = :f"), {"f": file_id}
    )
    drive(world, run, until="rebuild_clusters")

    assert world.items(run)[speaker_id] == ("skipped_privacy", "consent_declined")
    assert speaker_uuid not in world.os.docs[V5]
    assert world.engine.calls == [], "a declined file's audio was sent to the engine"


def test_voiceprints_off_at_prepare_produce_skips_and_no_engine_call(world):
    file_id = world.file()
    speaker_id, speaker_uuid = world.speaker(file_id)
    policy.set_privacy_ceiling_resolver(lambda db, org: PrivacyCeiling(voiceprints=False))
    try:
        run = world.run()
        drive(world, run, until="embed_1")
        # P1: the scope itself records the skip, before any step re-checks the file.
        assert world.items(run)[speaker_id] == ("skipped_privacy", "policy_off")
        drive(world, run, until="rebuild_clusters")
    finally:
        policy.reset_privacy_ceiling_resolver()

    assert world.items(run)[speaker_id] == ("skipped_privacy", "policy_off")
    assert world.engine.calls == [] and speaker_uuid not in world.os.docs[V5]


def test_a_speaker_without_a_legacy_document_is_never_in_scope(world):
    file_id = world.file()
    absent, absent_uuid = world.speaker(file_id, in_source=False)
    run = world.run()
    drive(world, run, until="rebuild_clusters")
    assert absent not in world.items(run)
    assert absent_uuid not in world.os.docs[V5]
