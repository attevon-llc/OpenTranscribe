"""Delete a throwaway test account and every Postgres row it owns, the way the app does.

Not a test module (no ``test_`` prefix). The app's own account deletion
(``services/accounts/user_deletion_service``) is a hand-kept sequence of passes because several
foreign keys into ``user`` and ``media_file`` are ``NO ACTION`` (``task``, ``collection``,
``comment``, ...): a teardown that deletes ``"user"`` with its own short list of tables breaks
the day a withdrawal, a summary or an auto-label creates one the list lacks. Running the same
passes keeps the teardown correct as the schema grows
(``unit/models/test_user_deletion_fk_coverage.py`` derives the FKs those passes must cover).

A held file refuses the app's account deletion on purpose, so a test that holds a file (the
takedown flag, a platform or organization hold row, a collection hold) leaves its accounts behind
unless the teardown lifts the hold first. :func:`release_holds_of` does that through the app's own
release services, the way an operator would, before any account is deleted.

Postgres only. Object storage and OpenSearch copies are the caller's: a world that wrote them
removes them itself, and the API-purged litemode files leave none.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.content_hold import ContentHold
from app.models.content_hold import ContentHoldFile
from app.models.media import MediaFile
from app.models.user import User
from app.services.accounts.user_deletion_service import _delete_user_media_files
from app.services.accounts.user_deletion_service import _delete_user_owned_records
from app.services.accounts.user_deletion_service import _delete_user_speakers
from app.services.accounts.user_deletion_service import hand_over_org_content
from app.services.holds import content_hold_service
from app.services.takedown.takedown_service import TakedownActor
from app.services.takedown.takedown_service import release_file

_RELEASE_REASON = "Released by the test teardown so the throwaway account can be deleted"


def release_holds_of(db: Session, user_ids: Iterable[int]) -> None:
    """Lift every legal hold on the files these accounts own, through the app's release services.

    Two mechanisms hold a file (``hold_guard``): the takedown's ``media_file.legal_hold`` flag,
    lifted by ``takedown_service.release_file``, and an unreleased ``content_hold`` row of any
    authority or scope, lifted by ``content_hold_service.release_hold``. The first account is
    the recorded actor: a platform actor may release anything, and the audit trail names a real
    user. A hold row that covers other files is released whole, as the endpoint does.
    """
    ids = [int(i) for i in user_ids]
    actor_user = db.get(User, ids[0]) if ids else None
    if actor_user is None:
        return
    actor = TakedownActor.platform(actor_user)
    flagged = db.scalars(
        select(MediaFile).where(MediaFile.user_id.in_(ids), MediaFile.legal_hold.is_(True))
    ).all()
    for file in flagged:
        release_file(db, file, actor=actor, clear_legal_hold=True, reason=_RELEASE_REASON)
    holds = db.scalars(
        select(ContentHold)
        .join(ContentHoldFile, ContentHoldFile.hold_id == ContentHold.id)
        .join(MediaFile, MediaFile.id == ContentHoldFile.media_file_id)
        .where(MediaFile.user_id.in_(ids), ContentHold.released_at.is_(None))
        .distinct()
    ).all()
    for hold in holds:
        change = content_hold_service.release_hold(
            db,
            org_id=hold.organization_id,
            authority=hold.authority,
            actor=actor_user,
            hold=hold,
            reason=_RELEASE_REASON,
        )
        content_hold_service.record_hold_change(db, None, actor_user, change)
        db.commit()
        content_hold_service.finish_hold_change(db, None, actor_user, change)


def delete_user_rows(db: Session, user_id: int) -> None:
    """Release the account's holds, then delete it and its Postgres rows; a missing account is fine.

    Raises whatever the database refuses (after rolling back), so a caller records the failure
    instead of leaving an account behind unseen.
    """
    user = db.get(User, user_id)
    if user is None:
        return
    try:
        release_holds_of(db, [user_id])
        hand_over_org_content(db, user_id)
        _delete_user_owned_records(db, user_id)
        _delete_user_speakers(db, user_id)
        _delete_user_media_files(db, user_id)
        db.delete(user)
        db.commit()
    except Exception:
        db.rollback()
        raise
