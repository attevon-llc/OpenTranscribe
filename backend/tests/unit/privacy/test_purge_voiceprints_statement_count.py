"""A voiceprint purge issues the same number of statements for 1 emptied cluster as for 4.

The relational half used to delete each emptied promoted cluster with its own statement, and ran
its cluster steps once per 5,000-id chunk: statements grew with the data. They are set-based now
(``id = ANY(array)``), so the count is a constant of the code path. Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

import uuid

import pytest
from app_plan import capture

from app.models.speaker import SpeakerProfile
from app.services.privacy.purge_scope import PurgeScope
from app.services.privacy.purge_voiceprints import purge_voiceprints_postgres
from tests.fixtures.speaker_cleanup_seams import make_cluster
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_speaker
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _world(db, label: str, clusters: int) -> PurgeScope:
    user = make_user(db, label)
    profile = SpeakerProfile(uuid=uuid.uuid4(), user_id=user.id, name=f"p-{label}")
    db.add(profile)
    db.flush()
    for i in range(clusters):
        speaker = make_speaker(
            db,
            user,
            make_file(db, user),
            name=f"SPEAKER_{i:02d}",
            display_name="Voice Name",
            identity_source="voiceprint",
        )
        make_cluster(db, user, speaker, promoted_to=profile.id, label=f"c{i}")
    db.commit()
    return PurgeScope(kind="user", user_id=user.id)


def test_statement_count_does_not_grow_with_the_number_of_emptied_clusters(db_session):
    small = _world(db_session, "vpsc1", 1)
    large = _world(db_session, "vpsc4", 4)

    one = capture(db_session, lambda: purge_voiceprints_postgres(db_session, small))
    four = capture(db_session, lambda: purge_voiceprints_postgres(db_session, large))

    assert len(one) == len(four), (len(one), len(four))
