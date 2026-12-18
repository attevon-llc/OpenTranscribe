"""The ``profile`` purge scope: one speaker profile's voiceprints (issue #1132).

A profile is purged when its consent is withdrawn, when it is deleted, and when it expires on the
retention schedule (``profile_lifecycle``, ``retention_steps``). The scope names:

* ``profile_ids`` / ``profile_uuids``: the profile (its embedding document is ``profile_<uuid>``);
* ``speaker_ids``: the speakers linked to it WHEN THE PURGE WAS REQUESTED. A purge reverts the
  voiceprint-made links and a profile delete unlinks every member, so "speakers whose
  ``profile_id`` is the profile" is empty by the second pass; the snapshot is what keeps both
  passes, the matches, the history and the residual measures looking at the same speakers.

Speakers of a held or quarantined file are never in scope (the same rule as every scope,
:func:`purge_file_guard.unprotected_file_pred`): a hold keeps that recording's voiceprints, and the
purge reports how many files it left. The profile's own averaged embedding is always deleted.

The functions return SQL conditions for :class:`purge_scope.PurgeScope` to hand out; they hold no state.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import false
from sqlalchemy import or_
from sqlalchemy import select

if TYPE_CHECKING:
    from app.services.privacy.purge_scope import PurgeScope

#: Ids per ``IN (...)`` list, as in :mod:`purge_voiceprints`.
_CHUNK = 5000


def _in_chunks(column: Any, ids: tuple[int, ...]) -> Any:
    return or_(*(column.in_(ids[i : i + _CHUNK]) for i in range(0, len(ids), _CHUNK)))


def linked_speaker_clause(scope: PurgeScope, speaker: Any) -> Any:
    """``speaker`` is linked to a profile of the scope now, or was when the purge was requested."""
    parts = []
    if scope.profile_ids:
        parts.append(speaker.profile_id.in_(scope.profile_ids))
    if scope.speaker_ids:
        parts.append(_in_chunks(speaker.id, scope.speaker_ids))
    return or_(*parts) if parts else false()


def tenant_filters(scope: PurgeScope, model: Any) -> list[Any]:
    """The files holding a linked speaker; nothing of any other table (see ``sql_filters``)."""
    from app.models.media import MediaFile
    from app.models.speaker import Speaker

    if model is MediaFile:
        return [
            MediaFile.id.in_(
                select(Speaker.media_file_id).where(linked_speaker_clause(scope, Speaker))
            )
        ]
    return [false()]


def sql_filters(scope: PurgeScope, model: Any) -> list[Any]:
    """Conditions of ``scope`` over ``MediaFile`` (protection-aware) and ``SpeakerProfile``."""
    from app.models.media import MediaFile
    from app.models.speaker import SpeakerProfile
    from app.services.privacy.purge_file_guard import unprotected_file_pred

    if model is MediaFile:
        return [*tenant_filters(scope, MediaFile), unprotected_file_pred()]
    if model is SpeakerProfile:
        # The profile itself is the purge's subject, held voices or not: its averaged embedding
        # is what a withdrawal or a deletion removes. (A tenant scope spares such a profile.)
        return [SpeakerProfile.id.in_(scope.profile_ids)] if scope.profile_ids else [false()]
    return [false()]


def speaker_clauses(scope: PurgeScope, speaker: Any) -> list[Any]:
    """Conditions selecting the scope's speakers among ``speaker`` rows (an entity or an alias)."""
    from app.models.media import MediaFile

    return [
        linked_speaker_clause(scope, speaker),
        speaker.media_file_id.in_(select(MediaFile.id).where(*sql_filters(scope, MediaFile))),
    ]
