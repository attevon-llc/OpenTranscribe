"""The public ids the orphan sweep compares against the speaker indices, read page by page.

A library can hold millions of speakers, so the uuids are read through a keyset on the primary
key (``app/db/keyset.py``), never in one ``.all()``. Functions take a ``Session`` and never
commit.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.keyset import Keyset
from app.db.keyset import after
from app.db.keyset import split_page
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerProfile

PAGE_SIZE = 5000


def _uuids(
    db: Session, model: type[Speaker] | type[SpeakerProfile] | type[SpeakerCluster]
) -> set[str]:
    keyset = Keyset([model.id], ["asc"])
    found: set[str] = set()
    cursor = None
    while True:
        stmt = after(
            select(model.id, model.uuid).order_by(*keyset.order_by()).limit(PAGE_SIZE + 1),
            keyset,
            cursor,
        )
        page, token = split_page(db.execute(stmt).all(), PAGE_SIZE, keyset)
        found.update(str(row.uuid) for row in page)
        if token is None:
            return found
        cursor = keyset.parse(token)


def speaker_uuids(db: Session) -> set[str]:
    """The uuid of every speaker row."""
    return _uuids(db, Speaker)


def profile_uuids(db: Session) -> set[str]:
    """The uuid of every speaker-profile row."""
    return _uuids(db, SpeakerProfile)


def cluster_uuids(db: Session) -> set[str]:
    """The uuid of every speaker-cluster row."""
    return _uuids(db, SpeakerCluster)
