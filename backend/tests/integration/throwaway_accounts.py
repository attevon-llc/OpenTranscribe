"""Delete a throwaway test account and every Postgres row it owns, the way the app does.

Not a test module (no ``test_`` prefix). The app's own account deletion
(``services/accounts/user_deletion_service``) is a hand-kept sequence of passes because several
foreign keys into ``user`` and ``media_file`` are ``NO ACTION`` (``task``, ``collection``,
``comment``, ...): a teardown that deletes ``"user"`` with its own short list of tables breaks
the day a withdrawal, a summary or an auto-label creates one the list lacks. Running the same
passes keeps the teardown correct as the schema grows
(``unit/models/test_user_deletion_fk_coverage.py`` derives the FKs those passes must cover).

Postgres only. Object storage and OpenSearch copies are the caller's: a world that wrote them
removes them itself, and the API-purged litemode files leave none.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.user import User
from app.services.accounts.user_deletion_service import _delete_user_media_files
from app.services.accounts.user_deletion_service import _delete_user_owned_records
from app.services.accounts.user_deletion_service import _delete_user_speakers
from app.services.accounts.user_deletion_service import hand_over_org_content


def delete_user_rows(db: Session, user_id: int) -> None:
    """Delete the account and its Postgres rows in one transaction; a missing account is fine.

    Raises whatever the database refuses (after rolling back), so a caller records the failure
    instead of leaving an account behind unseen.
    """
    user = db.get(User, user_id)
    if user is None:
        return
    try:
        hand_over_org_content(db, user_id)
        _delete_user_owned_records(db, user_id)
        _delete_user_speakers(db, user_id)
        _delete_user_media_files(db, user_id)
        db.delete(user)
        db.commit()
    except Exception:
        db.rollback()
        raise
