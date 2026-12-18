"""Speaker identity history (issue #1336): the bulk writer, the purge's delete, and the reader.

ORM writes of a speaker's name, link or suggestion are recorded by the flush listener in
:mod:`app.models.speaker_identity_event`. A bulk ``UPDATE speaker`` bypasses the flush, so the
function that runs one records its rows here, in the same transaction
(``tests/unit/speakers/test_speaker_identity_source_discipline.py`` fails a bulk write that does not).

The rows are append-only in the database (``speaker_identity_event_guard``, v462). The only
deletes are the speaker's own ``ON DELETE CASCADE`` and :func:`forget_voiceprint_events`, which a
voiceprint purge runs under the ``opentranscribe.voiceprint_purge`` switch.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING
from typing import Any

from app.models.speaker_identity_event import EVENT_KINDS
from app.models.speaker_identity_event import SpeakerIdentityEvent
from app.services.speakers.speaker_identity_history_queries import delete_voiceprint_events
from app.services.speakers.speaker_identity_history_queries import file_owner_row
from app.services.speakers.speaker_identity_history_queries import insert_bulk_events
from app.services.speakers.speaker_identity_history_queries import profile_refs
from app.services.speakers.speaker_identity_history_queries import recent_events

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from sqlalchemy.sql import Select


def record_bulk_identity_events(
    db: Session,
    speaker_ids: Iterable[int],
    *,
    kind: str,
    user_id: int | None,
    detail: dict[str, Any],
) -> int:
    """Append one history row per speaker a bulk ``UPDATE`` changed. Does not commit.

    No before/after values: a bulk path does not read each row, and the only one (the voiceprint
    purge) removes values a voiceprint wrote, which must not be copied anywhere. ``detail`` is an
    origin record (ids only) with an ``origin`` key.

    Returns:
        The number of rows written.
    """
    if kind not in EVENT_KINDS:
        raise ValueError(f"unknown identity event kind {kind!r}")
    ids = sorted({int(i) for i in speaker_ids})
    if not ids:
        return 0
    return insert_bulk_events(
        db,
        ids,
        kind=kind,
        user_id=user_id,
        origin=str(detail.get("origin") or "")[:64] or None,
        detail=detail,
    )


def forget_voiceprint_events(db: Session, speaker_ids: Select[Any]) -> int:
    """Delete the ``voiceprint`` history rows of these speakers (a voiceprint purge). No commit.

    The switch is set LOCAL to the transaction and put back right after, so nothing else that
    runs in it can delete history.

    Args:
        db: The purge's session.
        speaker_ids: A ``SELECT speaker.id`` of the purge's scope.

    Returns:
        The number of rows deleted.
    """
    return delete_voiceprint_events(db, speaker_ids)


def _profile_refs(db: Session, events: list[SpeakerIdentityEvent]) -> dict[int, dict[str, Any]]:
    """``profile_id`` -> ``{"uuid", "name"}`` for every profile the events name that still exists."""
    wanted = {
        int(value["profile_id"])
        for e in events
        for value in (e.before_value, e.after_value)
        if value and isinstance(value.get("profile_id"), int)
    }
    if not wanted:
        return {}
    return profile_refs(db, wanted)


def _public_values(
    value: dict[str, Any] | None, profiles: dict[int, dict[str, Any]]
) -> dict[str, Any] | None:
    """A stored before/after, with the internal profile id replaced by the profile's uuid/name."""
    if value is None:
        return None
    out = {k: v for k, v in value.items() if k != "profile_id"}
    if "profile_id" in value:
        pid = value["profile_id"]
        out["profile"] = (
            profiles.get(int(pid), {"uuid": None, "name": None, "deleted": True})
            if pid is not None
            else None
        )
    return out


def list_identity_history(
    db: Session, speaker: Any, viewer: Any, *, limit: int = 50
) -> list[dict[str, Any]]:
    """The speaker's history, newest first, as the viewer may see it.

    The caller has authorized the speaker (``require_speaker_access``: tenant, quarantine, share,
    platform grant). Here:

    * while the file's voiceprints are off, the ``voiceprint`` rows are withheld, exactly like
      the name, link and suggestion they describe (``hides_provenance``);
    * the person who acted is named only to a viewer who may see ``identity.by``
      (:func:`app.services.speakers.speaker_provenance_view.visible_actors`); otherwise ``actor.user`` is
      ``null`` and only ``actor.kind`` is given.

    Args:
        db: The request's session.
        speaker: The authorized speaker row.
        viewer: A ``ProvenanceViewer``.
        limit: At most this many rows.
    """
    from app.services.privacy.redact_view import PrivacyView
    from app.services.speakers.speaker_provenance_view import visible_actors

    events = recent_events(
        db,
        speaker.id,
        include_voiceprint=PrivacyView(db).voiceprints(int(speaker.media_file_id)).enabled,
        limit=limit,
    )
    if not events:
        return []
    file_row = file_owner_row(db, speaker.media_file_id)
    actors = visible_actors(
        db, viewer, file_row, (e.actor_user_id for e in events if e.actor_user_id)
    )
    profiles = _profile_refs(db, events)
    out: list[dict[str, Any]] = []
    for e in events:
        user = actors.get(int(e.actor_user_id)) if e.actor_user_id is not None else None
        out.append(
            {
                "uuid": e.uuid,
                "kind": e.kind,
                "at": e.created_at,
                "actor": {"kind": e.actor_kind, "user": user},
                "origin": e.origin,
                "model": e.model,
                "confidence": e.confidence,
                "before": _public_values(e.before_value, profiles),
                "after": _public_values(e.after_value, profiles),
            }
        )
    return out
