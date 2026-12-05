"""The §1.3 error table, one case per engine status, on a real run row and real items."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.engine_client import embed as embed_mod
from app.engine_client.embed import EmbedCallError
from app.services.voiceprint_upgrade.embed_phase import MAX_ATTEMPTS
from app.services.voiceprint_upgrade.runner import run_one_step
from tests.unit._vpu_fakes import V5
from tests.unit._vpu_fakes import drive
from tests.unit._vpu_fakes import install
from tests.unit._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


@pytest.fixture
def ready(monkeypatch, db_session, normal_user):
    """A run at ``embed_3`` with one file of one speaker pending."""
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    speaker_id, speaker_uuid = world.speaker(world.file())
    run = world.run()
    drive(world, run, until="embed_3")
    return world, run, speaker_id, speaker_uuid


def _attempts(db, run, speaker_id) -> int:
    return int(
        db.execute(
            text(
                "SELECT attempts FROM voiceprint_upgrade_item WHERE run_id = :r AND speaker_id = :s"
            ),
            {"r": run.id, "s": speaker_id},
        ).scalar_one()
    )


def test_resource_exhausted_waits_the_engines_delay_and_is_not_an_attempt(ready, db_session):
    world, run, sid, _ = ready
    world.engine.error = EmbedCallError("RESOURCE_EXHAUSTED", retry_after_s=7.0)
    outcome = run_one_step(run.uuid)
    assert outcome.countdown is not None and 7.0 <= outcome.countdown <= 8.0
    assert world.items(run)[sid] == ("pending", None) and _attempts(db_session, run, sid) == 0


def test_unavailable_counts_an_attempt_and_backs_off_then_fails(ready, db_session):
    world, run, sid, _ = ready
    world.engine.error = EmbedCallError("UNAVAILABLE")
    first = run_one_step(run.uuid)
    assert first.countdown == pytest.approx(15.0)
    assert world.items(run)[sid] == ("pending", None) and _attempts(db_session, run, sid) == 1
    for _ in range(MAX_ATTEMPTS - 1):
        run_one_step(run.uuid)
    assert world.items(run)[sid] == ("failed", "engine_failed")


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("INVALID_ARGUMENT", ("failed", "decode_error")),
        ("NOT_FOUND", ("skipped_media_missing", "media_missing")),
    ],
)
def test_permanent_statuses_settle_the_items(ready, status, expected):
    world, run, sid, _ = ready
    world.engine.error = EmbedCallError(status)
    run_one_step(run.uuid)
    assert world.items(run)[sid] == expected


def test_failed_precondition_pauses_and_writes_nothing(ready):
    world, run, sid, suuid = ready
    world.engine.error = EmbedCallError("FAILED_PRECONDITION")
    outcome = run_one_step(run.uuid)
    after = world.reload(run)
    assert outcome.countdown is None
    assert (after.state, after.pause_reason) == ("paused", "engine_model_changed")
    assert world.items(run)[sid] == ("pending", None) and suuid not in world.os.docs[V5]


def test_a_reply_from_another_model_pauses_and_writes_nothing(ready):
    world, run, sid, suuid = ready
    world.engine.model_revision = "someone/else@0000"
    run_one_step(run.uuid)
    after = world.reload(run)
    assert (after.state, after.pause_reason) == ("paused", "engine_model_changed")
    assert world.items(run)[sid] == ("pending", None) and suuid not in world.os.docs[V5]


def test_an_unpinned_model_fails_closed(ready, monkeypatch):
    from app.services.voiceprint_upgrade import fingerprint

    world, run, sid, suuid = ready
    monkeypatch.setattr(fingerprint, "_v5_meta", dict)
    monkeypatch.setattr(
        fingerprint.embedding_models,
        "SPEAKER_EMBEDDING_MODEL",
        fingerprint.embedding_models.SpeakerEmbeddingModelPin("m", None, None),
    )
    run_one_step(run.uuid)
    after = world.reload(run)
    assert (after.state, after.pause_reason) == ("paused", "model_unpinned")
    assert world.engine.calls == [] and suuid not in world.os.docs[V5]


def test_a_stop_during_the_engine_call_discards_the_results(ready, db_session, monkeypatch):
    world, run, sid, suuid = ready
    real = world.engine.__call__

    def stop_midway(request, deadline_s):
        db_session.execute(
            text("UPDATE voiceprint_upgrade_run SET state = 'stopped' WHERE id = :r"), {"r": run.id}
        )
        return real(request, deadline_s)

    monkeypatch.setattr(embed_mod, "grpc_transport", stop_midway)
    outcome = run_one_step(run.uuid)
    assert outcome.countdown is None
    assert world.items(run)[sid] == ("pending", None) and suuid not in world.os.docs[V5]
