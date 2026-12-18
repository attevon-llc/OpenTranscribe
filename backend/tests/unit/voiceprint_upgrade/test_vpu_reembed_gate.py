"""The review re-embed cannot re-create an erased voiceprint (P2 and P3 on the review queue).

A ``low_quality`` review drives a re-embed at interactive priority. It is refused unless the
review is open, of that kind and names this speaker; the speaker must pass the run's own checks
(row, consent, policy, and the legacy document while a legacy index exists); and the checks run
again after the write.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services.privacy.purge_scope import PurgeScope
from app.services.privacy.purge_voiceprints import purge_voiceprints_postgres
from app.services.voiceprint_upgrade.reembed import ReembedResult
from app.services.voiceprint_upgrade.reembed import reembed_speaker
from tests.unit.support._vpu_fakes import SOURCE
from tests.unit.support._vpu_fakes import V5
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


@pytest.fixture
def reviewed(monkeypatch, db_session, normal_user):
    """A run whose one speaker came out ``low_quality``: an open review, no v5 vector."""
    world = install(monkeypatch, db_session, normal_user.id)
    install_identity_fakes(world, monkeypatch)
    f = world.file()
    sid, suuid = world.speaker(f)
    world.engine.quality[suuid] = 0.10
    run = world.run()
    review_uuid = None

    def review_of(speaker_id: int):
        return db_session.execute(
            text(
                "SELECT uuid, resolved_at, resolution FROM speaker_identity_review "
                "WHERE speaker_id = :s"
            ),
            {"s": speaker_id},
        ).one()

    drive(world, run, until="verify")
    review_uuid = str(review_of(sid)[0])
    world.engine.quality[suuid] = 0.90  # the voice is clear this time
    return world, run, f, sid, suuid, review_uuid, review_of


def test_a_clear_voice_is_written_and_closes_its_review(reviewed):
    world, _, _, sid, suuid, review_uuid, review_of = reviewed
    assert reembed_speaker(suuid, review_uuid) is ReembedResult.WRITTEN
    assert suuid in world.os.docs[V5]
    assert review_of(sid)[2] == "kept"


def test_a_purge_after_the_run_voids_the_review_and_nothing_is_written(reviewed, db_session):
    world, run, _, sid, suuid, review_uuid, review_of = reviewed
    drive(world, run)
    assert world.reload(run).state == "complete" and SOURCE not in world.os.docs
    purge_voiceprints_postgres(db_session, PurgeScope(kind="user", user_id=world.user_id))
    calls_before = len(world.engine.calls)

    assert reembed_speaker(suuid, review_uuid) is ReembedResult.REFUSED
    assert suuid not in world.os.docs[V5], "an erased voice came back through its review"
    assert review_of(sid)[2] == "gone"
    assert len(world.engine.calls) == calls_before, "the erased voice's audio reached the engine"


def test_a_review_of_another_speaker_is_refused(reviewed):
    world, _, f, _, _, review_uuid, _ = reviewed
    _, other_uuid = world.speaker(f)
    assert reembed_speaker(other_uuid, review_uuid) is ReembedResult.REFUSED
    assert other_uuid not in world.os.docs[V5]


def test_a_voice_erased_from_the_legacy_index_is_not_re_embedded(reviewed):
    world, _, _, _, suuid, review_uuid, _ = reviewed
    calls_before = len(world.engine.calls)
    del world.os.docs[SOURCE][suuid]  # an erasure ran while the legacy index still exists
    assert reembed_speaker(suuid, review_uuid) is ReembedResult.NOT_ALLOWED
    assert suuid not in world.os.docs[V5] and len(world.engine.calls) == calls_before


def test_a_purge_racing_the_write_deletes_the_new_vector(reviewed, db_session):
    world, _, _, sid, suuid, review_uuid, review_of = reviewed

    def purge_now():
        purge_voiceprints_postgres(db_session, PurgeScope(kind="user", user_id=world.user_id))

    world.os.after_write.append(purge_now)
    assert reembed_speaker(suuid, review_uuid) is ReembedResult.NOT_ALLOWED
    assert suuid not in world.os.docs[V5], "the raced vector survived the check after write"
    assert review_of(sid)[2] == "gone"


def test_a_closed_review_is_refused(reviewed):
    world, _, _, _, suuid, review_uuid, _ = reviewed
    assert reembed_speaker(suuid, review_uuid) is ReembedResult.WRITTEN
    assert reembed_speaker(suuid, review_uuid) is ReembedResult.REFUSED
