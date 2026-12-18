"""SQL of the speaker identity re-verify (#1334).

The repository layer of :mod:`app.services.privacy.identity_reverify`. Every function takes the
session first and never commits. The clause builders are the v449 backfill's own predicates,
pinned to the migration's SQL by ``tests/unit/test_identity_source_reverify.py``. Plans:
``tests/unit/privacy/test_identity_reverify_plans.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.system_settings import SystemSettings
from app.services.speakers.speaker_identity_history import record_bulk_identity_events
from app.utils.speaker_identity_detail import ORIGIN_V449_BACKFILL
from app.utils.speaker_identity_source import BACKFILL_RECORD_SETTING_KEY
from app.utils.speaker_identity_source import VOICEPRINT
from app.utils.speaker_identity_source import cleared_provenance_values

#: ``origin`` of the identity-history row a cleared stamp gets.
ORIGIN_IDENTITY_REVERIFY = "identity_reverify"


def shape_clause() -> ColumnElement[bool]:
    """The v449 auto-accept shape, as a clause on ``Speaker``.

    It is ``v449.SHAPE_WHERE`` without its ``identity_source IS NULL``, so it also applies to the
    rows the backfill stamped.

    ``tests/unit/test_identity_source_reverify.py`` pins this and :func:`evidence_clause` to the
    migration's SQL on the same rows.
    """
    return and_(
        Speaker.suggestion_source == "profile_match",
        Speaker.verified.is_(True),
        Speaker.profile_id.isnot(None),
        func.coalesce(Speaker.suggested_name, "") != "",
        Speaker.display_name == Speaker.suggested_name,
        exists().where(
            SpeakerProfile.id == Speaker.profile_id, SpeakerProfile.name == Speaker.display_name
        ),
    )


def evidence_clause() -> ColumnElement[bool]:
    """The v449 evidence, as a clause on ``Speaker``.

    The profile existed before the speaker and another voice was linked to it first. NULL
    timestamps prove nothing and fail it.

    The inner EXISTS names ``Speaker`` two levels down, and auto-correlation only reaches the
    immediately enclosing SELECT, so without the explicit ``correlate`` it rendered
    ``FROM speaker AS speaker_1, speaker``: a cross join that read "any newer speaker anywhere"
    as evidence, so a stamp whose earlier voice was gone still held on any real database.
    """
    other = aliased(Speaker)
    return exists().where(
        SpeakerProfile.id == Speaker.profile_id,
        Speaker.created_at > SpeakerProfile.created_at,
        exists()
        .where(
            other.profile_id == SpeakerProfile.id,
            other.id != Speaker.id,
            other.created_at < Speaker.created_at,
        )
        .correlate(Speaker, SpeakerProfile),
    )


def backfill_stamp_clause() -> ColumnElement[bool]:
    """Rows still carrying the backfill's own stamp, untouched since."""
    return and_(
        Speaker.identity_source == VOICEPRINT,
        Speaker.identity_source_detail["origin"].astext == ORIGIN_V449_BACKFILL,
    )


def scope_filters(organization_id: int | None, user_id: int | None) -> list[ColumnElement[bool]]:
    """Conditions on ``Speaker`` that keep a query inside an organization and/or user scope."""
    found: list[ColumnElement[bool]] = []
    if organization_id is not None:
        # The tenant is the FILE's: the pipeline never stamps speaker.organization_id.
        found.append(
            Speaker.media_file_id.in_(
                select(MediaFile.id).where(MediaFile.organization_id == organization_id)
            )
        )
    if user_id is not None:
        found.append(Speaker.user_id == user_id)
    return found


def recorded_backfill(db: Session) -> str | None:
    """The counts v449 recorded in ``system_settings``, as stored."""
    return db.execute(
        select(SystemSettings.value).where(SystemSettings.key == BACKFILL_RECORD_SETTING_KEY)
    ).scalar_one_or_none()


def stamped_speakers(db: Session, scope: Sequence[ColumnElement[bool]]) -> list[Row[Any]]:
    """``(id, uuid, evidence holds)`` of every row still carrying the backfill stamp."""
    return list(
        db.execute(
            select(Speaker.id, Speaker.uuid, and_(shape_clause(), evidence_clause()))
            .where(backfill_stamp_clause(), *scope)
            .order_by(Speaker.id)
        ).all()
    )


def unmarked_shape_counts(db: Session, scope: Sequence[ColumnElement[bool]]) -> tuple[int, int]:
    """Unmarked rows with the auto-accept shape, and those of them that also have the evidence."""
    unmarked, with_evidence = db.execute(
        select(func.count(), func.count().filter(evidence_clause())).where(
            Speaker.identity_source.is_(None), shape_clause(), *scope
        )
    ).one()
    return int(unmarked or 0), int(with_evidence or 0)


def files_with_voiceprint_summary(
    db: Session, scope: Sequence[ColumnElement[bool]]
) -> list[Row[Any]]:
    """``(id, uuid)`` of files with a stored summary and a speaker a voiceprint named."""
    return list(
        db.execute(
            select(MediaFile.id, MediaFile.uuid)
            .where(
                MediaFile.summary_data.isnot(None),
                exists().where(
                    Speaker.media_file_id == MediaFile.id,
                    Speaker.identity_source == VOICEPRINT,
                    *scope,
                ),
            )
            .order_by(MediaFile.id)
        ).all()
    )


def _on_unprotected_file() -> ColumnElement[bool]:
    """``Speaker`` belongs to a file nobody holds and that is not quarantined."""
    from app.services.privacy.purge_file_guard import unprotected_file_pred

    return Speaker.media_file_id.in_(select(MediaFile.id).where(unprotected_file_pred()))


def count_protected(db: Session, speaker_ids: list[int]) -> int:
    """How many of ``speaker_ids`` sit on a held or quarantined file."""
    return int(
        db.execute(
            select(func.count()).where(Speaker.id.in_(speaker_ids), ~_on_unprotected_file())
        ).scalar_one()
    )


def clear_backfill_stamps(
    db: Session, speaker_ids: list[int], *, reason: str
) -> list[tuple[int, str]]:
    """Clear the backfill stamp of these rows and record each in the identity history.

    Returns ``(id, uuid)`` of those cleared. No commit.

    The ``WHERE`` repeats the stamp test, so a row a person or the matcher rewrote since the
    measurement keeps its new record, and the protection test, so a speaker of a file held or
    quarantined since is left as it is. The history rows (``reason`` in each detail) are written
    for exactly the rows the statement changed.
    """
    cleared = [
        (int(row[0]), str(row[1]))
        for row in db.execute(
            update(Speaker)
            .where(Speaker.id.in_(speaker_ids), backfill_stamp_clause(), _on_unprotected_file())
            .values(**cleared_provenance_values())
            .returning(Speaker.id, Speaker.uuid)
            .execution_options(synchronize_session=False)
        )
    ]
    record_bulk_identity_events(
        db,
        [speaker_id for speaker_id, _ in cleared],
        kind="confirmed",
        user_id=None,
        detail={
            "origin": ORIGIN_IDENTITY_REVERIFY,
            "previous_origin": ORIGIN_V449_BACKFILL,
            "reason": reason,
        },
    )
    return cleared
