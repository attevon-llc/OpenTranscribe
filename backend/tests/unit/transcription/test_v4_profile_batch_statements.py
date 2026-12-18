"""The v4 staging read loads a batch of profiles in a constant number of statements.

``_load_v4_profile_batch`` used to read each profile and its linked speakers one statement at a
time inside a loop (two per profile). It now asks for the batch at once, so the statement count
does not grow with the number of profiles touched. Needs Postgres; rolled back.
"""

from __future__ import annotations

import contextlib
import uuid

import pytest
from app_plan import capture
from fixtures.tag_world import make_file

from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.tasks.transcription import embeddings

pytestmark = pytest.mark.unit


def _world(db, user, profiles: int) -> set[int]:
    media = make_file(db, user)
    ids: set[int] = set()
    for i in range(profiles):
        profile = SpeakerProfile(user_id=user.id, name=f"p-{uuid.uuid4().hex[:6]}")
        db.add(profile)
        db.flush()
        db.add(
            Speaker(
                uuid=str(uuid.uuid4()),
                media_file_id=media.id,
                user_id=user.id,
                name=f"SPEAKER_{i:02d}",
                profile_id=profile.id,
            )
        )
        ids.add(profile.id)
    db.flush()
    return ids


@pytest.mark.parametrize("profiles", [2, 12])
def test_statement_count_does_not_grow_with_the_batch(
    db_session, normal_user, monkeypatch, profiles
):
    ids = _world(db_session, normal_user, profiles)
    monkeypatch.setattr(embeddings, "session_scope", lambda: contextlib.nullcontext(db_session))

    statements = capture(db_session, lambda: embeddings._load_v4_profile_batch(ids, {}, {}))

    assert len(statements) <= 2, [s.statement for s in statements]
