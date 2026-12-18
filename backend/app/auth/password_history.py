"""
Password history service for FedRAMP IA-5 compliance.

Provides functions to:
- Store new passwords in history
- Check if a password has been used recently
- Manage password history cleanup
"""

import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

from app.auth.password_policy import password_policy
from app.core.security import verify_password
from app.models.password_history import PasswordHistory
from app.models.user import User

logger = logging.getLogger(__name__)


def add_password_to_history(db: Session, user_id: int, password_hash: str) -> PasswordHistory:
    """
    Add a password hash to the user's password history.

    This should be called after a successful password change or user registration.
    Old entries beyond the history count limit are automatically cleaned up.

    Args:
        db: Database session
        user_id: The user's ID
        password_hash: The hashed password to store

    Returns:
        The created PasswordHistory record
    """
    # Create new history entry
    history_entry = PasswordHistory(
        user_id=user_id,
        password_hash=password_hash,
    )
    db.add(history_entry)
    db.flush()  # Get the ID without committing

    # Clean up old entries beyond the configured limit
    _cleanup_old_history(db, user_id)

    logger.debug(f"Added password to history for user {user_id}")
    return history_entry


def check_password_against_history(
    db: Session,
    user_id: int,
    plain_password: str,
) -> bool:
    """
    Check if a password has been used recently by the user.

    Retrieves the user's password history and checks if the new password
    matches any of the stored hashes (up to ``password_history_count``), **and**
    against the account's live ``hashed_password``.

    The live-column check is not redundant with the history rows even though every
    change writes one. It is the floor that survives the two states in which the
    history rows say nothing:

    * an account whose history was never seeded (any row created before its
      creation path called :func:`add_password_to_history`), and
    * a history whose entries this build cannot verify — which
      ``check_password_history`` deliberately treats as fail-OPEN, so without this
      the reuse control can be entirely off while reporting success.

    It cannot strand anyone: it refuses only the password the caller is already
    using, so "pick a different one" is always satisfiable. It is gated on the same
    ``enabled``/``history_count`` switches as the rest, so an operator who turned
    reuse prevention off still has it off.

    Args:
        db: Database session
        user_id: The user's ID
        plain_password: The plaintext password to check

    Returns:
        True if the password is OK (not in history), False if recently used
    """
    if not password_policy.enabled or password_policy.history_count <= 0:
        return True

    if _matches_current_password(db, user_id, plain_password):
        logger.warning("Password reuse detected: matches the account's current password")
        return False

    # Get password history for the user (ordered by created_at desc via relationship)
    history_entries = (
        db.query(PasswordHistory)
        .filter(PasswordHistory.user_id == user_id)
        .order_by(PasswordHistory.created_at.desc(), PasswordHistory.id.desc())
        .limit(password_policy.history_count)
        .all()
    )

    # Extract just the hashes
    password_hashes = [str(entry.password_hash) for entry in history_entries]

    # Use the password policy's check function
    return check_password_history(
        plain_password=plain_password,
        password_history=password_hashes,
        verify_func=verify_password,
    )


def _matches_current_password(db: Session, user_id: int, plain_password: str) -> bool:
    """Whether *plain_password* is the account's password right now.

    Reads the live ``user.hashed_password`` rather than a history row, so it holds
    for an account with no history at all. Unverifiable here means "not a match",
    not an error: the column legitimately holds the ``EXTERNAL_AUTH_NO_PASSWORD``
    sentinel for a directory-managed identity, which is not a passlib hash and
    raises. Those accounts have no local password to reuse.

    Args:
        db: Database session
        user_id: The user's ID
        plain_password: The plaintext password to check

    Returns:
        True only on a confirmed match.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not user.hashed_password:
        return False

    try:
        return bool(verify_password(plain_password, str(user.hashed_password)))
    except ValueError:
        # passlib's UnknownHashError (the EXTERNAL_AUTH_NO_PASSWORD sentinel) is a ValueError.
        logger.debug(
            "Current-password comparison skipped: stored hash is unreadable", exc_info=True
        )
        return False


def _cleanup_old_history(db: Session, user_id: int) -> int:
    """
    Remove password history entries beyond the configured limit.

    Args:
        db: Database session
        user_id: The user's ID

    Returns:
        Number of entries deleted
    """
    if password_policy.history_count <= 0:
        return 0

    # Get IDs of entries to keep (most recent N)
    keep_entries = (
        db.query(PasswordHistory.id)
        .filter(PasswordHistory.user_id == user_id)
        .order_by(PasswordHistory.created_at.desc(), PasswordHistory.id.desc())
        .limit(password_policy.history_count)
        .all()
    )
    keep_ids = [entry.id for entry in keep_entries]

    if not keep_ids:
        return 0

    # Delete entries not in the keep list
    deleted = (
        db.query(PasswordHistory)
        .filter(
            PasswordHistory.user_id == user_id,
            ~PasswordHistory.id.in_(keep_ids),
        )
        .delete(synchronize_session=False)
    )

    if deleted > 0:
        logger.debug(f"Cleaned up {deleted} old password history entries for user {user_id}")

    return deleted


def check_password_history(
    plain_password: str,
    password_history: list[str],
    verify_func: Callable[[str, str], bool],
) -> bool:
    """Check if a password has been used recently.

    **Fails OPEN on an entry the verifier cannot read**, and that is deliberate —
    see the comment on the ``unverifiable`` branch below. Do not "fix" it into a
    refusal without reading it.

    Args:
        plain_password: The plaintext password to check
        password_history: List of previous password hashes (most recent first)
        verify_func: Function to verify password against hash (e.g., verify_password)

    Returns:
        True if password is OK (not in history), False if recently used
    """
    if not password_policy.enabled or password_policy.history_count <= 0:
        return True

    # Check against the last N passwords
    history_to_check = password_history[: password_policy.history_count]

    checked = 0
    unverifiable = 0

    for old_hash in history_to_check:
        if not old_hash:
            continue
        try:
            if verify_func(plain_password, old_hash):
                logger.warning("Password reuse detected in history check")
                return False
            checked += 1
        except Exception:
            # An entry we cannot verify is NOT evidence that the password is
            # unused — we simply do not know. Keep going, but say so out loud:
            # this used to log at debug, i.e. invisibly in production, so a
            # history that had silently stopped being checked looked identical
            # to one that passed (issue #324).
            unverifiable += 1
            logger.exception("Could not verify a password-history entry")

    if unverifiable:
        # Deliberately NOT fail-closed. Rejecting the new password would leave
        # the user on their CURRENT password — a guaranteed reuse — which is
        # worse than possibly permitting an old one. So allow the change and
        # make the degradation alertable instead. `password_history.py` narrows
        # the blast radius by refusing the CURRENT password from the live
        # `hashed_password` column separately, which does not depend on any
        # history row being readable.
        #
        # The cause is NOT FIPS_MODE, whatever this message used to say, and a
        # runbook that starts by checking FIPS_MODE will find nothing wrong.
        # `core/security._create_password_context` registers pbkdf2_sha256,
        # bcrypt_sha256 AND bcrypt in *both* branches — only the default for
        # NEW hashes differs — so flipping FIPS_MODE leaves every existing hash
        # verifiable. What actually reaches this branch is a stored value that
        # is not a readable passlib hash: the `EXTERNAL_AUTH_NO_PASSWORD`
        # sentinel, a truncated or otherwise corrupted row, a hash written by
        # some other application against a shared database, or a scheme whose
        # passlib backend is missing at runtime (e.g. an incompatible `bcrypt`
        # wheel), which raises rather than returning False.
        level = logger.critical if checked == 0 else logger.error
        level(
            "Password-history check was %s: %d of %d entries could not be "
            "verified. The reuse control is %s. Inspect those password_history "
            "rows: something is stored there that this build's password context "
            "cannot parse (corrupt/truncated row, a non-passlib sentinel, or a "
            "hashing backend that failed to load). Changing FIPS_MODE is NOT a "
            "cause — every scheme is registered for verification in both modes.",
            "completely blind" if checked == 0 else "degraded",
            unverifiable,
            unverifiable + checked,
            "NOT being enforced" if checked == 0 else "partially enforced",
        )

    return True
