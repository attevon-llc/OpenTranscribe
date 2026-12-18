"""Batch accept reads the files' privacy scopes once, however many files the batch spans."""

from __future__ import annotations

import pytest

from app.services.clustering.speaker_clustering_service import SpeakerClusteringService
from tests.fixtures.query_budget import count_statements
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_speaker

pytestmark = pytest.mark.usefixtures("speaker_os_seams", "speaker_assignment_seams")

# The privacy view's batched file-scope read: exactly these three columns, nothing else.
_SCOPE_READ = (
    r"SELECT media_file\.id AS media_file_id, media_file\.user_id AS media_file_user_id, "
    r"media_file\.organization_id AS media_file_organization_id\s+FROM media_file"
)


def _suggestions(db, user, files: int) -> list[str]:
    """One voiceprint suggestion per file: the case that asks the privacy view per speaker."""
    uuids = [
        str(
            make_speaker(
                db,
                user,
                make_file(db, user),
                suggested_name=f"Person {i}",
                suggestion_source="voice_match",
                confidence=0.9,
            ).uuid
        )
        for i in range(files)
    ]
    db.commit()
    return uuids


def _accept(db, user, uuids: list[str]) -> list[str]:
    with count_statements(db.connection()) as log:
        result = SpeakerClusteringService(db).batch_verify_speakers(
            speaker_uuids=uuids, user_id=user.id, action="accept", organization_id=None
        )
    assert result["updated_count"] == len(uuids), result  # the batch really accepted every one
    return log.matching(_SCOPE_READ)


def test_scope_reads_do_not_grow_with_the_number_of_files(db_session, normal_user):
    small = _accept(db_session, normal_user, _suggestions(db_session, normal_user, 2))
    large = _accept(db_session, normal_user, _suggestions(db_session, normal_user, 6))
    assert len(small) == len(large) == 1, (small, large)
