"""Verify gates the deletion of the legacy indexes; a clean run deletes all three and completes."""

from __future__ import annotations

import pytest

from app.core.embedding_models import get_speaker_index_v3
from app.core.embedding_models import get_speaker_index_v3_backup
from app.services.voiceprint_upgrade.runner import run_one_step
from tests.unit.support._vpu_fakes import SOURCE
from tests.unit.support._vpu_fakes import V5
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit

LEGACY = (SOURCE, get_speaker_index_v3(), get_speaker_index_v3_backup())


@pytest.fixture
def world(monkeypatch, db_session, normal_user):
    built = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(built, monkeypatch)
    for name in LEGACY:
        built.os.docs.setdefault(name, {})
    return built


def test_a_verify_mismatch_pauses_and_never_deletes_the_legacy_indexes(world):
    _, speaker_uuid = world.speaker(world.file())
    run = world.run()
    drive(world, run, until="verify")
    del world.os.docs[V5][speaker_uuid]  # a migrated vector went missing
    drive(world, run)

    after = world.reload(run)
    assert (after.state, after.pause_reason) == ("paused", "verify_mismatch")
    assert all(name in world.os.docs for name in LEGACY), "legacy deleted after a mismatch"
    assert [event for event, _ in world.notified] == ["voiceprint_upgrade_paused"]


def test_a_clean_run_deletes_all_three_legacy_indexes_and_completes(world):
    world.speaker(world.file())
    run = world.run()
    drive(world, run)

    after = world.reload(run)
    assert after.state == "complete" and after.finished_at is not None
    assert not any(name in world.os.docs for name in LEGACY)
    assert [event for event, _ in world.notified] == ["voiceprint_upgrade_complete"]
    assert after.totals["done"] == 1 and after.totals["total"] == 1


def test_a_legacy_index_that_survives_its_delete_keeps_the_run_open(world):
    world.speaker(world.file())
    world.os.indices.undeletable.add(SOURCE)
    run = world.run()
    drive(world, run, until="finish")
    outcome = run_one_step(run.uuid)
    assert outcome.countdown is not None, "a failed delete must be retried, not end the chain"
    assert world.reload(run).state == "verifying" and SOURCE in world.os.docs
