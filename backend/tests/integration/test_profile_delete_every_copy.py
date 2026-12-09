"""Deleting a profile removes every copy of it: row, index documents, objects (issue #1132, R2).

Before #1132 the delete route removed the row and the profile's own embedding document and left
the voiceprint document of every speaker that had been linked to it, plus (when the object delete
failed) the avatar. The assertions here probe each store directly. Needs the live stack
(PostgreSQL, OpenSearch, MinIO, Redis).
"""

from __future__ import annotations

import os

import pytest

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
    seeded = pl.seed("pdel")
    yield seeded
    pl.cleanup_all(seeded)


def test_deleting_a_profile_leaves_no_copy_in_the_database_index_or_object_store(life, monkeypatch):
    queued = pl.capture_purges(monkeypatch)
    ids = pl.doc_ids(life)
    assert pl.count_docs(ids) == 3, (
        "the seed must have put the profile and both speakers in the index"
    )
    assert pl.avatar_exists(life.world.avatar_key)

    db = SessionLocal()
    try:
        profile = db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).one()
        actor = db.get(User, life.world.user_id)
        task_id = profile_lifecycle.delete_profile(db, profile, actor=actor)
    finally:
        db.close()

    assert task_id
    result = pl.run_queued_purge(queued)

    db = SessionLocal()
    try:
        assert db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).count() == 0
        # The linked speakers survive as unnamed rows of their recordings, unlinked.
        rows = db.query(Speaker).filter(Speaker.id.in_(life.speaker_ids)).all()
        assert len(rows) == 2 and all(r.profile_id is None for r in rows)
    finally:
        db.close()
    assert pl.count_docs(ids) == 0, "a voiceprint of the deleted profile is still in the index"
    assert not pl.avatar_exists(life.world.avatar_key)
    # The purge's own measurement agrees: it is the deletion report.
    assert result.residual().ok, result.residual().counts
    assert result.counts()["opensearch"]["speaker_docs_deleted"] == 2
