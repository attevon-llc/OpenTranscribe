"""``GET /speaker-profiles/profiles``: statements do not grow with the owners shared in (#1337 P5).

Each owner is its own privacy scope, and the list resolved the gender policy of every scope
with its own handful of queries (5,420 statements for a member who sees about 1,000 owners).
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest

from app.core.security import get_password_hash
from tests.fixtures.media_rows import add_collection
from tests.fixtures.media_rows import add_media_file
from tests.fixtures.media_rows import grant_collection
from tests.fixtures.query_budget import count_statements

pytestmark = pytest.mark.unit


def _shared_profile(db, member, n):
    from app.models.speaker import Speaker
    from app.models.speaker import SpeakerProfile
    from app.models.user import User

    for i in range(n):
        owner = User(
            email=f"owner_{uuid_pkg.uuid4().hex[:10]}@example.com",
            full_name=f"Owner {i}",
            hashed_password=get_password_hash("x" * 12),
            is_active=True,
            role="user",
        )
        db.add(owner)
        db.flush()
        profile = SpeakerProfile(uuid=uuid_pkg.uuid4(), user_id=owner.id, name=f"Profile {i}")
        db.add(profile)
        db.flush()
        media = add_media_file(
            db, owner.id, prefix=f"f{i}", suffix="mp4", content_type="video/mp4", commit=False
        )
        collection = add_collection(db, owner, media, name=f"c{i}", commit=False)
        grant_collection(db, collection, member)
        db.add(
            Speaker(
                uuid=uuid_pkg.uuid4(),
                user_id=owner.id,
                media_file_id=media.id,
                name="SPEAKER_00",
                profile_id=profile.id,
                verified=True,
            )
        )
    db.commit()


def test_statements_do_not_grow_with_shared_owners(as_owner):
    _shared_profile(as_owner.db, as_owner.user, 2)
    with count_statements(as_owner.db.connection()) as small:
        r2 = as_owner.get("/api/speaker-profiles/profiles")
    _shared_profile(as_owner.db, as_owner.user, 10)
    with count_statements(as_owner.db.connection()) as large:
        r12 = as_owner.get("/api/speaker-profiles/profiles")

    assert (len(r2.json()["items"]), len(r12.json()["items"])) == (
        2,
        12,
    )  # control: the rows came back
    assert large.count == small.count, large.describe()
