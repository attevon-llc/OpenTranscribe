"""The re-match writes review rows, never identities, and reads cosine in the right space.

The #674 trap: an OpenSearch ``cosinesimil`` ``_score`` of 0.80 is RAW cosine 0.60. Against the
0.75 auto-link threshold that is NOT a match, so the speaker gets a ``low_confidence`` review. The
test feeds the score through the real ``msearch_profile_knn_batch`` with a fake client; comparing
the unconverted score would see 0.80 ≥ 0.75 and stay silent.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services.opensearch_service import profiles as os_profiles
from tests.unit.support._vpu_fakes import drive
from tests.unit.support._vpu_fakes import install
from tests.unit.support._vpu_fakes import install_identity_fakes

pytestmark = pytest.mark.unit


@pytest.fixture
def world(monkeypatch, db_session, normal_user):
    return install(monkeypatch, db_session, normal_user.id)


def test_a_disagreeing_match_proposes_the_candidate_with_its_raw_cosine(world, monkeypatch):
    fakes = install_identity_fakes(world, monkeypatch)
    old, new = world.profile("Old"), world.profile("New")
    sid, suuid = world.speaker(
        world.file(), display_name="Old", profile_id=old, identity_source="voiceprint"
    )
    fakes.knn[suuid] = [
        {"profile_id": new, "similarity": 0.88},
        {"profile_id": old, "similarity": 0.80},
    ]
    run = world.run()
    drive(world, run, until="catchup")
    assert world.reviews() == [(sid, "rematch_disagrees", new, pytest.approx(0.88))]


def test_the_current_profile_on_top_needs_no_review(world, monkeypatch):
    fakes = install_identity_fakes(world, monkeypatch)
    p = world.profile()
    _, suuid = world.speaker(
        world.file(), display_name="Pat", profile_id=p, identity_source="voiceprint"
    )
    fakes.knn[suuid] = [{"profile_id": p, "similarity": 0.93}]
    drive(world, world.run(), until="catchup")
    assert world.reviews() == []


def test_a_blocked_candidate_is_never_proposed(world, monkeypatch, db_session):
    fakes = install_identity_fakes(world, monkeypatch)
    old, blocked = world.profile("Old"), world.profile("Blocked")
    sid, suuid = world.speaker(
        world.file(), display_name="Old", profile_id=old, identity_source="voiceprint_link"
    )
    db_session.execute(
        text("INSERT INTO speaker_profile_blacklist (speaker_id, profile_id) VALUES (:s, :p)"),
        {"s": sid, "p": blocked},
    )
    fakes.knn[suuid] = [{"profile_id": blocked, "similarity": 0.95}]
    drive(world, world.run(), until="catchup")
    assert world.reviews() == [(sid, "low_confidence", None, None)]


def test_rerunning_the_phase_creates_no_duplicate(world, monkeypatch, db_session):
    fakes = install_identity_fakes(world, monkeypatch)
    old, new = world.profile("Old"), world.profile("New")
    _, suuid = world.speaker(
        world.file(), display_name="Old", profile_id=old, identity_source="voiceprint"
    )
    fakes.knn[suuid] = [{"profile_id": new, "similarity": 0.9}]
    run = world.run()
    drive(world, run, until="catchup")
    db_session.execute(
        text("UPDATE voiceprint_upgrade_run SET phase = 'rematch', cursor = '{}' WHERE id = :r"),
        {"r": run.id},
    )
    drive(world, run, until="catchup")
    assert len(world.reviews()) == 1


class _ScoreClient:
    """Answers the profile kNN msearch with one hit at a given OpenSearch ``_score``."""

    def __init__(self, profile_id: int, score: float):
        self.hit = {"_score": score, "_source": {"profile_id": profile_id, "profile_name": "x"}}

    def msearch(self, body):
        return {"responses": [{"hits": {"hits": [self.hit]}} for _ in body[::2]]}


def test_an_opensearch_score_is_converted_before_the_threshold(world, monkeypatch):
    """#674: _score 0.80 is raw 0.60 < 0.75, so the identity is NOT confirmed: low_confidence."""
    fakes = install_identity_fakes(world, monkeypatch)
    from app.services.voiceprint_upgrade import rematch

    p = world.profile()
    sid, _ = world.speaker(
        world.file(), display_name="Pat", profile_id=p, identity_source="voiceprint"
    )
    monkeypatch.setattr(rematch, "msearch_profile_knn_batch", os_profiles.msearch_profile_knn_batch)
    monkeypatch.setattr(os_profiles._client, "opensearch_client", _ScoreClient(p, 0.80))
    monkeypatch.setattr(os_profiles, "ensure_indices_exist", lambda: None)
    drive(world, world.run(), until="catchup")
    assert fakes.knn == {}
    assert world.reviews() == [(sid, "low_confidence", None, None)]


def test_the_rematch_knn_is_limited_to_the_files_accessible_profiles(world, monkeypatch):
    """A profile the upload matcher could not propose for this file is never a candidate."""
    from app.services.voiceprint_upgrade import rematch

    fakes = install_identity_fakes(world, monkeypatch)
    own, foreign = world.profile("Own"), world.profile("Foreign")
    sid, suuid = world.speaker(
        world.file(), display_name="Own", profile_id=own, identity_source="voiceprint"
    )
    fakes.knn[suuid] = [
        {"profile_id": foreign, "similarity": 0.97},
        {"profile_id": own, "similarity": 0.90},
    ]
    monkeypatch.setattr(
        rematch, "accessible_profiles", lambda db, page: {sp.media_file_id: {own} for sp in page}
    )
    drive(world, world.run(), until="catchup")
    assert fakes.accessible and fakes.accessible[0] == {own}
    assert world.reviews() == [], "a profile outside the file's reach was proposed"
