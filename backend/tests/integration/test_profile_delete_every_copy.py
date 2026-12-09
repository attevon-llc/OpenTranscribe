"""Deleting a profile removes every copy of it: row, index documents, objects (issue #1132, R2).

Before #1132 the delete route removed the row and the profile's own embedding document and left
the voiceprint document of every speaker that had been linked to it, plus (when the object delete
failed) the avatar. The assertions here probe each store directly. Needs the live stack
(PostgreSQL, OpenSearch, MinIO, Redis).
"""

from __future__ import annotations

import pytest

from app.db.base import SessionLocal
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.privacy import profile_lifecycle
from tests.fixtures.privacy_purge import capture_purges
from tests.integration import privacy_lifecycle_world as pl

pytestmark = pl.LIVE_STORE_MARKS


@pytest.fixture
def life():
    seeded = None
    try:
        seeded = pl.seed("pdel")
        yield seeded
    finally:
        if seeded is not None:
            pl.cleanup_all(seeded)


def test_deleting_a_profile_leaves_no_copy_in_the_database_index_or_object_store(life, monkeypatch):
    queued = capture_purges(monkeypatch)
    ids = pl.doc_ids(life)
    assert pl.count_docs(ids) == 3, (
        "the seed must have put the profile and both speakers in the index"
    )
    assert pl.avatar_exists(life.world.avatar_key)

    db = SessionLocal()
    try:
        profile, actor = pl.profile_and_actor(db, life)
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
