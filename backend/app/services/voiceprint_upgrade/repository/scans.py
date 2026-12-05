"""Keyset scans the rebuild and re-match phases page through (profiles, clusters, speakers)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.voiceprint_upgrade.repository._common import page as _page


@dataclass(frozen=True)
class ProfileRef:
    """A speaker profile to rebuild, with the owner scope the rebuild groups by."""

    id: int
    uuid: str
    user_id: int
    organization_id: int | None


def profiles_to_rebuild(
    db: Session, run_id: int, max_phase: int, after_profile_id: int, limit: int
) -> list[ProfileRef]:
    """Profiles linked to a speaker of the run whose item phase is at most ``max_phase``.

    Driven from ``speaker_profile``'s primary key (keyset ``id > after``) with an ``EXISTS``
    probe through ``idx_speaker_profile_id`` and ``ix_voiceprint_upgrade_item_speaker``, so a
    page costs its own size, not the run's.
    """
    rows = db.execute(
        text(
            "SELECT p.id, p.uuid, p.user_id, p.organization_id FROM speaker_profile p "
            "WHERE p.id > :after AND EXISTS ("
            "  SELECT 1 FROM speaker sp JOIN voiceprint_upgrade_item i ON i.speaker_id = sp.id "
            "  WHERE sp.profile_id = p.id AND i.run_id = :run AND i.phase <= :phase) "
            "ORDER BY p.id LIMIT :limit"
        ),
        {"after": after_profile_id, "run": run_id, "phase": max_phase, "limit": _page(limit)},
    ).all()
    return [
        ProfileRef(int(i), str(u), int(o), int(g) if g is not None else None) for i, u, o, g in rows
    ]


@dataclass(frozen=True)
class ClusterRef:
    """A speaker cluster holding at least one speaker whose vector this run wrote."""

    id: int
    uuid: str
    user_id: int
    organization_id: int | None


def clusters_to_rebuild(
    db: Session, run_id: int, after_cluster_id: int, limit: int
) -> list[ClusterRef]:
    """Clusters with a member whose item is ``done`` (keyset on the cluster's primary key)."""
    rows = db.execute(
        text(
            "SELECT c.id, c.uuid, c.user_id, c.organization_id FROM speaker_cluster c "
            "WHERE c.id > :after AND EXISTS ("
            "  SELECT 1 FROM speaker_cluster_member m "
            "  JOIN voiceprint_upgrade_item i ON i.speaker_id = m.speaker_id "
            "  WHERE m.cluster_id = c.id AND i.run_id = :run AND i.status = 'done') "
            "ORDER BY c.id LIMIT :limit"
        ),
        {"after": after_cluster_id, "run": run_id, "limit": _page(limit)},
    ).all()
    return [
        ClusterRef(int(i), str(u), int(o), int(g) if g is not None else None) for i, u, o, g in rows
    ]


@dataclass(frozen=True)
class RematchSpeaker:
    """A speaker of the run with a v5 vector and a linked identity."""

    speaker_id: int
    speaker_uuid: str
    media_file_id: int
    user_id: int
    organization_id: int | None
    profile_id: int


_REMATCH_SQL = """
    SELECT i.speaker_id, sp.uuid, sp.media_file_id, mf.user_id, mf.organization_id, sp.profile_id
    FROM voiceprint_upgrade_item i
    JOIN speaker sp ON sp.id = i.speaker_id
    JOIN media_file mf ON mf.id = sp.media_file_id
    WHERE i.run_id = :run AND i.status = 'done' AND i.speaker_id > :after
      AND sp.profile_id IS NOT NULL AND {identity}
    ORDER BY i.speaker_id LIMIT :limit
"""


def _rematch_page(db: Session, identity: str, params: dict[str, Any]) -> list[RematchSpeaker]:
    rows = db.execute(text(_REMATCH_SQL.format(identity=identity)), params).all()
    return [
        RematchSpeaker(int(s), str(u), int(f), int(o), int(g) if g is not None else None, int(p))
        for s, u, f, o, g, p in rows
    ]


def machine_identity_speakers(
    db: Session, run_id: int, after_speaker_id: int, limit: int
) -> list[RematchSpeaker]:
    """Done speakers whose identity is machine-assigned NOW (``voiceprint`` / ``voiceprint_link``).

    Read at the time of the rematch, so a speaker a person changed since scope is not included.
    Keyset on ``speaker_id`` over ``uq_voiceprint_upgrade_item_run_speaker``.
    """
    return _rematch_page(
        db,
        "sp.identity_source IN ('voiceprint', 'voiceprint_link')",
        {"run": run_id, "after": after_speaker_id, "limit": _page(limit)},
    )


def human_linked_speakers(
    db: Session, run_id: int, after_speaker_id: int, limit: int
) -> list[RematchSpeaker]:
    """Done speakers linked by a person (``human``, or NULL with a profile: NULL reads as human)."""
    return _rematch_page(
        db,
        "(sp.identity_source = 'human' OR sp.identity_source IS NULL)",
        {"run": run_id, "after": after_speaker_id, "limit": _page(limit)},
    )
