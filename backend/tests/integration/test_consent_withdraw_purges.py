"""Withdrawing a profile's consent deletes its voiceprints and keeps the person's name (#1132).

Real stores: the profile's embedding and its speakers' voiceprint documents are gone after the
purge the withdrawal queued, measured directly; the profile row, its name, its avatar and the
human-made links stay; one append-only ``withdraw`` record is the evidence. Needs the live stack.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text

from app.db.base import SessionLocal
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.services.privacy import profile_lifecycle
from tests.integration import privacy_lifecycle_world as pl

pytestmark = [
    pytest.mark.integration,
    pytest.mark.xdist_group("erasure_receipt_e2e"),
    pytest.mark.skipif(
        os.environ.get("SKIP_S3") == "True" or os.environ.get("SKIP_OPENSEARCH") == "True",
        reason="needs the live MinIO and OpenSearch",
    ),
]


@pytest.fixture
def life():
    seeded = pl.seed("pwd")
    yield seeded
    pl.cleanup_all(seeded)


def test_withdrawal_deletes_every_voiceprint_and_keeps_the_name_and_links(life, monkeypatch):
    queued = pl.capture_purges(monkeypatch)
    ids = pl.doc_ids(life)
    assert pl.count_docs(ids) == 3

    db = SessionLocal()
    try:
        profile = db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).one()
        actor = db.get(User, life.world.user_id)
        assert actor is not None
        outcome = profile_lifecycle.withdraw(db, profile, actor=actor)
    finally:
        db.close()
    result = pl.run_queued_purge(queued)

    assert pl.count_docs(ids) == 0, "a voiceprint survived the withdrawal"
    assert result.residual().ok, result.residual().counts
    db = SessionLocal()
    try:
        profile = db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).one()
        assert (profile.name, profile.consent_state) == ("erw profile", "withdrawn")
        assert profile.embedding_count == 0
        assert pl.avatar_exists(life.world.avatar_key)
        linked = db.query(Speaker).filter(Speaker.profile_id == life.profile_id).count()
        assert linked == 2, "the person's own links are not biometric and stay"
        record = db.execute(
            text(
                "SELECT action, method, notice_key FROM voiceprint_consent_record "
                "WHERE uuid = CAST(:u AS uuid)"
            ),
            {"u": outcome.consent_record_uuid},
        ).one()
        assert tuple(record) == ("withdraw", "subject_self", None)
    finally:
        db.close()


def test_a_second_withdrawal_adds_no_record_and_purges_again(life, monkeypatch):
    queued = pl.capture_purges(monkeypatch)
    db = SessionLocal()
    try:
        profile = db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).one()
        actor = db.get(User, life.world.user_id)
        assert actor is not None
        first = profile_lifecycle.withdraw(db, profile, actor=actor)
        second = profile_lifecycle.withdraw(db, profile, actor=actor)
    finally:
        db.close()

    assert first.consent_record_uuid == second.consent_record_uuid
    assert len(queued) == 2
