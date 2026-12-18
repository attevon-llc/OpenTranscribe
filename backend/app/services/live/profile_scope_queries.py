"""The statements behind a live session's voiceprint scope (the repository layer).

Each query names the index it uses; ``tests/unit/live/test_live_profile_scope_queries.py`` reads the
plans. Nothing here commits: the caller owns the transaction.
"""

from __future__ import annotations

import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Integer
from sqlalchemy import any_
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import ARRAY

from app.models.speaker import SpeakerProfile
from app.services.privacy.profile_consent_gate import profile_consent_clause

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class ProfileRef:
    """One profile that has a usable voiceprint: its keys and the stamp of its last rebuild."""

    id: int
    uuid: uuid_pkg.UUID
    embedded_at: datetime


def profiles_with_voiceprint(
    db: Session, profile_ids: Collection[int], *, consent_required: bool
) -> list[ProfileRef]:
    """The given profiles that hold a voiceprint, ordered by id (the primary key).

    A profile the privacy gate's profile layer withholds is out too: under restriction, or without
    a granted consent while ``consent_required``. It is the same clause the batch matcher applies
    (``profile_consent_gate.profile_consent_clause``), so live is never wider than batch.

    A profile is out when its ``voice_state`` is not ``ok`` (``needs_sample``: the upgrade left
    it no vector), when it never had an embedding, or when every member speaker was dropped
    from its average (a declined-consent file contributes no voice, so such a profile has no
    ``embedding_count`` or no ``last_embedding_update``).

    One statement for the whole set: ``id = ANY(array)`` uses the primary key (``psycopg2``
    interpolates the array client side, so there is no bound-parameter limit).
    """
    if not profile_ids:
        return []
    ids = literal(sorted(profile_ids), ARRAY(Integer))
    rows = db.execute(
        select(SpeakerProfile.id, SpeakerProfile.uuid, SpeakerProfile.last_embedding_update)
        .where(
            SpeakerProfile.id == any_(ids),
            SpeakerProfile.voice_state == "ok",
            SpeakerProfile.embedding_count > 0,
            SpeakerProfile.last_embedding_update.is_not(None),
            profile_consent_clause(consent_required),
        )
        .order_by(SpeakerProfile.id)
    ).all()
    return [ProfileRef(int(r[0]), r[1], r[2]) for r in rows]
