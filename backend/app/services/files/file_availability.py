"""The ONE availability rule: may this file appear on a normal read surface?

A file is **unavailable** when it is

* **trashed** (``deleted_at`` set, issue #1101): unavailable to EVERYONE on every normal read
  surface, including a platform bypass. Only the trash routes, which resolve a file with their
  own lookup, reach a trashed file; or
* **quarantined** (taken down, issue #1253) and the platform role did not reach this row
  (``takedown_predicates.quarantine_exempt``: single-tenant admin, or a support grant covering
  the row's tenant in multi-tenant mode). Visibility is platform-only, including for the
  organization admin who placed an organization takedown.

Every read path asks this module, never the flags: ``tests/unit/test_file_availability_single_source.py``
fails on a read of ``MediaFile.is_quarantined`` / ``MediaFile.deleted_at`` anywhere else in
``app/`` that is not allowlisted with a reason (the takedown actions, the review surfaces, and
the destroy/erasure paths, which must see unavailable rows). Erasure and account deletion must
INCLUDE trashed files, so ``tests/unit/test_erasure_ignores_availability.py`` forbids them to
import this module.

  * :func:`exclude_unavailable` / :func:`available_pred` - the SQL form for lists, counts and
    facets (``include_quarantined`` = the list exemption, :func:`unavailable_list_exempt`).
  * :func:`is_unavailable_for` / :func:`is_unavailable` - the per-resource form the lookup
    choke points (``uuid_helpers.get_file_by_uuid_with_permission``) turn into a 404.
  * :func:`unavailable_among` - which of a batch of uuids are unavailable, for the post-filters
    over index-backed results (search hits, chat evidence, aggregation, persisted citations).
  * :func:`index_availability` / :func:`index_availability_by_id` / :func:`unavailable_file_states`
    - the value every OpenSearch writer stamps into a document's ``availability`` field
    (``search/availability_field``, issues #1101, #1253), so the index can exclude the trash and
    the quarantine itself. A file both trashed and quarantined reads ``trashed``: the trash has
    no exemption, so it is the stronger state.
  * :func:`is_notification_suppressed` / :func:`is_notification_suppressed_for_uuid` /
    :func:`filter_suppressed_file_uuids` - the WebSocket-push twin: an unavailable file's
    identity must not reach a recipient over a live event any more than through a read surface
    (``services/notifications/file_ws_event.send_ws_event_for_file`` is the required call site, issue #908).
    A trashed file's events are dropped for everyone: its active task was cancelled at trash time.
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from collections.abc import Iterable
from collections.abc import Sequence
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import and_
from sqlalchemy import exists
from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Query
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.db.session_utils import session_or_own
from app.models.media import MediaFile
from app.services.search.availability_field import AVAILABLE
from app.services.search.availability_field import QUARANTINED
from app.services.search.availability_field import TRASHED
from app.services.takedown.takedown_predicates import is_review_admin
from app.services.takedown.takedown_predicates import quarantine_exempt
from app.utils.uuid_parse import parse_uuid_or_none

if TYPE_CHECKING:
    from app.services.access.platform_bypass import PlatformBypass

logger = logging.getLogger(__name__)


# --- SQL form ---------------------------------------------------------------------------------


def available_pred(*, include_quarantined: bool = False) -> ColumnElement[bool]:
    """The SQL condition "this ``MediaFile`` row may appear on a normal read surface".

    Always excludes trashed rows. Excludes quarantined rows unless ``include_quarantined``
    (the list exemption, :func:`unavailable_list_exempt`). ``is_(False)`` rather than
    ``!= True`` keeps the partial index usable; the column is NOT NULL with a false default.
    """
    live = MediaFile.deleted_at.is_(None)
    if include_quarantined:
        return live
    return and_(live, MediaFile.is_quarantined.is_(False))


def unavailable_pred(*, include_quarantined: bool = False) -> ColumnElement[bool]:
    """The complement of :func:`available_pred`, for building exclusion sets.

    The bare ``is_quarantined`` (NOT NULL), not ``IS TRUE``: PostgreSQL proves a partial
    index's ``WHERE is_quarantined OR legal_hold`` from the bare column but not from the
    ``IS TRUE`` test, so ``IS TRUE`` read every row of ``media_file`` (measured 2026-12-13:
    50,000 rows sequentially against 500 through the trash and takedown partial indexes).
    """
    trashed = MediaFile.deleted_at.is_not(None)
    if include_quarantined:
        return trashed
    return or_(trashed, MediaFile.is_quarantined)


def file_is_available(
    file_id_column: Any, *, include_quarantined: bool = False
) -> ColumnElement[bool]:
    """``NOT EXISTS`` form of "the file ``file_id_column`` points at is not unavailable".

    Replaces ``file_id NOT IN (SELECT id FROM media_file WHERE <unavailable>)``: Postgres cannot
    turn ``NOT IN (subquery)`` into an anti-join (it is NULL-sensitive) and falls back to a
    non-hashed SubPlan. Every caller already restricts ``file_id_column`` to a positive set, so
    the one case where the two forms differ (a NULL ``file_id``: ``NOT IN`` drops the row,
    ``NOT EXISTS`` keeps it) never reaches this predicate.
    ``correlate_except(MediaFile)`` keeps ``media_file`` inside the subquery even when the outer
    query also joins it.
    """
    unavailable = unavailable_pred(include_quarantined=include_quarantined)
    return ~exists().where(MediaFile.id == file_id_column, unavailable).correlate_except(MediaFile)


# Generic so a column-projecting RowReturningQuery keeps its row type through the filter.
def exclude_unavailable[QueryT: Query[Any]](
    query: QueryT, *, include_quarantined: bool = False
) -> QueryT:
    """Drop unavailable files from a query selecting from / filtering ``MediaFile``.

    Args:
        query: A query over ``MediaFile``.
        include_quarantined: The list exemption (:func:`unavailable_list_exempt`); never
            derived from the bare admin role. Trashed rows are dropped regardless.
    """
    return query.filter(available_pred(include_quarantined=include_quarantined))


def unavailable_list_exempt(bypass: PlatformBypass) -> bool:
    """List/query form of the quarantine exemption: ``include_quarantined`` for the SQL form.

    A list has no single row to ask ``allows`` about, so it uses the bypass's own list reach
    (``sees_all_in_scope``): every admin in single mode, only an organization grant in
    multi-tenant mode. It never exempts the trash.
    """
    return bypass.sees_all_in_scope


# --- per-resource form ------------------------------------------------------------------------


def is_unavailable(file: MediaFile, *, platform_reached: bool = False) -> bool:
    """Whether ``file`` must be treated as non-existent.

    Args:
        file: The loaded media file.
        platform_reached: True only where the platform role already reached this row
            (``bypass.allows`` on the row's tenant). It exempts a quarantine, never the trash.
    """
    if getattr(file, "deleted_at", None) is not None:
        return True
    return bool(getattr(file, "is_quarantined", False)) and not platform_reached


def is_unavailable_for(bypass: PlatformBypass, file: MediaFile) -> bool:
    """:func:`is_unavailable` with the exemption decided by this request's bypass."""
    if getattr(file, "deleted_at", None) is not None:
        return True
    return is_quarantine_hidden_for(bypass, file)


def is_quarantine_hidden_for(bypass: PlatformBypass, file: MediaFile) -> bool:
    """Whether ``file``'s quarantine hides it from this request. The trash is not considered.

    For a route that must still reach a trashed file (an Art. 17 erasure destroys the trash too)
    but must not reach a takedown the caller cannot see.
    """
    if not bool(getattr(file, "is_quarantined", False)):
        return False
    return not quarantine_exempt(bypass, file)


def unavailable_among(
    db: Session,
    file_uuids: Iterable[str | uuid_pkg.UUID | None],
    *,
    include_quarantined: bool = False,
) -> set[str]:
    """The subset of ``file_uuids`` whose file is unavailable (trashed or quarantined), as strings.

    One query over exactly the given ids; an empty input, or one with only falsy ids, returns
    ``set()`` without querying. A query error propagates: callers drop hits on the strength of
    this answer, so an exception must fail the read rather than pass every hit through.

    Args:
        db: Database session.
        file_uuids: Candidate file uuids, as the caller's hits carry them.
        include_quarantined: The list exemption: then only trashed files count as unavailable.
    """
    ids = {file_uuid for file_uuid in file_uuids if file_uuid}
    if not ids:
        return set()
    rows = (
        db.query(MediaFile.uuid)
        .filter(MediaFile.uuid.in_(ids), unavailable_pred(include_quarantined=include_quarantined))
        .all()
    )
    return {str(row[0]) for row in rows}


# --- index form -------------------------------------------------------------------------------


def _index_value(deleted_at: Any, quarantined: bool) -> str:
    if deleted_at is not None:
        return TRASHED
    return QUARANTINED if quarantined else AVAILABLE


def index_availability(file: MediaFile) -> str:
    """Return the ``availability`` value a document of ``file`` must carry.

    The ``availability`` value a document of ``file`` must carry: trashed, quarantined or
    available, in that precedence.
    """
    return _index_value(
        getattr(file, "deleted_at", None), bool(getattr(file, "is_quarantined", False))
    )


def index_availability_by_id(db: Session, file_ids: Iterable[int]) -> dict[int, str]:
    """:func:`index_availability` for a batch of file ids, in ONE query.

    An id with no row is absent from the result (a purged file has no documents to stamp). A
    query error propagates: a writer must not guess a value it could not read.
    """
    ids = sorted({int(i) for i in file_ids if i is not None})
    if not ids:
        return {}
    rows = (
        db.query(MediaFile.id, MediaFile.deleted_at, MediaFile.is_quarantined)
        .filter(MediaFile.id.in_(ids))
        .all()
    )
    return {int(row[0]): _index_value(row[1], bool(row[2])) for row in rows}


def unavailable_file_states(db: Session) -> dict[int, str]:
    """Every trashed or quarantined file's id and the value its documents must read.

    The set the reconcile stamps. One indexed query; quarantine is rare and the trash is
    bounded by its retention window.
    """
    rows = (
        db.query(MediaFile.id, MediaFile.deleted_at, MediaFile.is_quarantined)
        .filter(unavailable_pred())
        .order_by(MediaFile.id)
        .all()
    )
    return {int(row[0]): _index_value(row[1], bool(row[2])) for row in rows}


# --- WebSocket notification form --------------------------------------------------------------


def _release(db: Session | None) -> None:
    """Roll back a borrowed session whose statement failed, so its owner can go on using it."""
    if db is not None:
        db.rollback()


def _suppressed(deleted_at: Any, quarantined: bool, *, recipient_is_admin: bool) -> bool:
    if deleted_at is not None:
        return True
    return quarantined and not recipient_is_admin


def is_notification_suppressed(
    file_id: int, recipient_user_id: int, db: Session | None = None
) -> bool:
    """Whether a file-scoped task notification to ``recipient_user_id`` must be dropped.

    Consulted by ``notification_service.send_task_notification`` before it attaches file
    metadata (filename/content_type/file_size) to a WebSocket event: an unavailable file's
    identity must not reach a recipient through the notification funnel any more than through
    the read surfaces. A quarantined file's events still reach a review admin; a trashed file's
    reach no one.

    Deliberately does NOT cover the §512(g) takedown/release owner notices: those pass the file's
    identity in ``extra``, never as ``file_id``, so the owner always learns of their takedown.

    Reads through ``db`` when the caller is a request (one session per request); a Celery task
    passes none and a short session of its own is opened. **Fails CLOSED**: a DB error
    suppresses the notification. A missed event is one live-update
    frame the SPA reconciles on its next poll; a leaked one is a filename disclosure. Logged at
    WARNING so a persistent DB problem stays visible.
    """
    try:
        with session_or_own(db) as session:
            row = (
                session.query(MediaFile.deleted_at, MediaFile.is_quarantined)
                .filter(MediaFile.id == file_id)
                .first()
            )
            if row is None:
                return False
            if row[0] is None and not row[1]:
                return False
            return _suppressed(
                row[0], bool(row[1]), recipient_is_admin=is_review_admin(session, recipient_user_id)
            )
    except SQLAlchemyError as e:  # fail CLOSED, see docstring
        _release(db)
        logger.warning(
            f"Notification suppression check failed for file {file_id}; "
            f"suppressing as a precaution: {e}",
            exc_info=True,
        )
        return True


def is_notification_suppressed_for_uuid(
    file_uuid: str | uuid_pkg.UUID, recipient_user_id: int, db: Session | None = None
) -> bool:
    """UUID-keyed twin of :func:`is_notification_suppressed` (most tasks hold only a uuid).

    Fails CLOSED like the original, and further: a uuid that does not parse or resolves to no
    row is suppressed, because a uuid has no meaning by construction and a miss is at least as
    likely an upstream typo or race as a genuinely deleted row.
    """
    try:
        normalized = parse_uuid_or_none(file_uuid)
        if normalized is None:
            return True

        with session_or_own(db) as session:
            row = (
                session.query(MediaFile.deleted_at, MediaFile.is_quarantined)
                .filter(MediaFile.uuid == normalized)
                .first()
            )
            if row is None:
                return True
            if row[0] is None and not row[1]:
                return False
            return _suppressed(
                row[0], bool(row[1]), recipient_is_admin=is_review_admin(session, recipient_user_id)
            )
    except SQLAlchemyError as e:  # fail CLOSED, see docstring
        _release(db)
        logger.warning(
            f"Notification suppression check failed for file {file_uuid}; "
            f"suppressing as a precaution: {e}",
            exc_info=True,
        )
        return True


def filter_suppressed_file_uuids(
    file_uuids: Sequence[str | uuid_pkg.UUID], recipient_user_id: int, db: Session | None = None
) -> list[str]:
    """The disclosable subset of ``file_uuids`` for ``recipient_user_id``, in input order.

    The batch counterpart for a multi-file WebSocket event: ONE query for the whole list.
    Fails CLOSED (any exception returns ``[]``); a malformed or unresolvable uuid is dropped,
    because it cannot be proven available.
    """
    candidates = list(file_uuids)
    if not candidates:
        return []

    try:
        parsed: dict[str, uuid_pkg.UUID] = {}
        for raw in candidates:
            key = str(raw)
            if key in parsed:
                continue
            normalized = parse_uuid_or_none(raw)
            if normalized is not None:
                parsed[key] = normalized

        if not parsed:
            return []

        with session_or_own(db) as session:
            rows = (
                session.query(MediaFile.uuid, MediaFile.deleted_at, MediaFile.is_quarantined)
                .filter(MediaFile.uuid.in_(parsed.values()))
                .all()
            )
            state_by_key = {str(row[0]): (row[1], bool(row[2])) for row in rows}
            recipient_is_admin = is_review_admin(session, recipient_user_id)

        visible: list[str] = []
        for raw in candidates:
            key = str(raw)
            if key not in parsed:
                continue
            state = state_by_key.get(key)
            if state is None:
                continue
            if _suppressed(*state, recipient_is_admin=recipient_is_admin):
                continue
            visible.append(key)
        return visible
    except SQLAlchemyError as e:  # fail CLOSED, see docstring
        _release(db)
        logger.warning(
            f"Batch notification suppression check failed for {len(candidates)} file(s); "
            f"suppressing all as a precaution: {e}",
            exc_info=True,
        )
        return []
