"""A small speaker world for the query plan tests: one owner, files, speakers, a cluster, a profile."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from tests.fixtures.speaker_cleanup_seams import make_cluster
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_profile
from tests.fixtures.speaker_cleanup_seams import make_speaker


@dataclass
class World:
    owner: Any
    file: Any
    other_file: Any
    profile: Any
    speaker_a: Any
    speaker_b: Any
    loner: Any
    cluster: Any


def build_world(db, owner) -> World:
    """Two clustered speakers (A linked to the profile), one unclustered speaker in a second file."""
    file = make_file(db, owner)
    other_file = make_file(db, owner)
    profile = make_profile(db, owner, "Plan Person")
    speaker_a = make_speaker(
        db, owner, file, "A", profile_id=profile.id, display_name="Plan Person"
    )
    speaker_b = make_speaker(db, owner, file, "B")
    loner = make_speaker(db, owner, other_file, "L")
    cluster = make_cluster(db, owner, speaker_a, speaker_b, promoted_to=profile.id)
    db.commit()
    return World(owner, file, other_file, profile, speaker_a, speaker_b, loner, cluster)
