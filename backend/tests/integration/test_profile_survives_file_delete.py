"""Deleting a recording never deletes a named speaker profile (issue #1132, acceptance 1).

A regression guard, not a red-then-green test: this already held. It is pinned because the
profile delete became an everything-goes operation and the two must stay apart. Needs the live
stack.
"""

from __future__ import annotations

import pytest

from app.db.base import SessionLocal
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.files.file_cleanup_service import purge_media_file
from tests.integration import privacy_lifecycle_world as pl

pytestmark = pl.LIVE_STORE_MARKS


@pytest.fixture
def life():
    seeded = None
    try:
        seeded = pl.seed("psurv")
        yield seeded
    finally:
        if seeded is not None:
            pl.cleanup_all(seeded)


def test_the_profile_row_and_its_embedding_document_outlive_a_file_delete(life):
    file_id = life.world.file_ids[0]
    db = SessionLocal()
    try:
        purge_media_file(db, db.query(MediaFile).filter(MediaFile.id == file_id).one())
        db.commit()
    finally:
        db.close()

    db = SessionLocal()
    try:
        profile = db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).one()
        assert profile.name == "erw profile"
        # The other recording's speaker is still linked; only the deleted file's speaker went.
        assert db.query(Speaker).filter(Speaker.profile_id == life.profile_id).count() == 1
    finally:
        db.close()
    assert pl.count_docs([f"profile_{life.profile_uuid}"]) == 1
    assert pl.avatar_exists(life.world.avatar_key)
