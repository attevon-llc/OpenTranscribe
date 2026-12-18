"""When a password may or must change: minimum age and expiry (FedRAMP IA-5(1)(d)).

Split from ``password_policy.py`` (what a password must contain). Each function reads
the policy's settings through the ``password_policy`` singleton, the one place they
are read. Callers: ``login_completion``, ``users_self_service``, ``admin_audit_logs``.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta

from app.auth.password_policy import password_policy


def password_min_age_remaining(
    password_changed_at: datetime | None,
    current_time: datetime | None = None,
) -> timedelta | None:
    """How long until this password may be changed again (FedRAMP IA-5(1)(d)).

    Returns ``None`` when the change is permitted — which is the answer for a
    disabled policy, ``min_age_hours <= 0``, a password whose age is unknown,
    and one already old enough. A caller therefore refuses on
    ``if remaining is not None``, never on a truthiness test: the last second
    of the window is a truthy timedelta but the *zero* case means "allowed".

    ``password_changed_at is None`` deliberately permits the change rather
    than refusing it. NULL is "no recorded change" (external identities, rows
    seeded before the column was maintained), and reading absent data as a
    fresh password would lock those accounts out of the one operation that
    would populate it.

    This control is about *voluntary* changes only. Callers must exempt an
    administrator-initiated reset and a ``must_change_password`` hold — a user
    held for a forced change whose password was set moments ago by the admin
    doing the holding would otherwise be refused at both ends: unable to use
    the app, and unable to change the password that is the reason.

    Args:
        password_changed_at: When the password was last changed (UTC).
        current_time: Current time for comparison (default: now UTC).

    Returns:
        The remaining wait, or None when the change is permitted now.
    """
    if (
        not password_policy.enabled
        or password_policy.min_age_hours <= 0
        or password_changed_at is None
    ):
        return None

    if current_time is None:
        current_time = datetime.now(UTC)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=UTC)
    if password_changed_at.tzinfo is None:
        password_changed_at = password_changed_at.replace(tzinfo=UTC)

    remaining = (
        password_changed_at + timedelta(hours=password_policy.min_age_hours)
    ) - current_time
    return remaining if remaining > timedelta(0) else None


def password_expiry_cutoff(current_time: datetime | None = None) -> datetime | None:
    """The instant before which a ``password_changed_at`` counts as expired.

    Exists so the row-at-a-time check and the SQL aggregate check are the
    same rule: ``admin.py``'s account-status report re-derived this cutoff
    inline with its own ``timedelta(days=settings.PASSWORD_MAX_AGE_DAYS)``,
    which meant disabling the policy did not disable the report's notion of
    expiry.

    Args:
        current_time: Current time for comparison (default: now UTC)

    Returns:
        The cutoff timestamp (UTC), or None when expiry is not enforced.
    """
    if not password_policy.enabled or password_policy.max_age_days <= 0:
        return None

    if current_time is None:
        current_time = datetime.now(UTC)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=UTC)

    return current_time - timedelta(days=password_policy.max_age_days)


def is_password_expired(
    password_changed_at: datetime | None,
    current_time: datetime | None = None,
) -> bool:
    """Check if a password has expired based on max age policy.

    Args:
        password_changed_at: When the password was last changed (UTC)
        current_time: Current time for comparison (default: now UTC)

    Returns:
        True if password is expired, False otherwise
    """
    cutoff = password_expiry_cutoff(current_time)
    if cutoff is None:
        return False

    if password_changed_at is None:
        # No recorded change time - treat as expired for safety
        return True

    # Ensure timezone-aware comparison
    if password_changed_at.tzinfo is None:
        password_changed_at = password_changed_at.replace(tzinfo=UTC)

    return password_changed_at <= cutoff


def get_days_until_expiration(
    password_changed_at: datetime | None,
    current_time: datetime | None = None,
) -> int | None:
    """Get the number of days until password expires.

    Args:
        password_changed_at: When the password was last changed (UTC)
        current_time: Current time for comparison (default: now UTC)

    Returns:
        Days until expiration (negative if expired), None if policy disabled
    """
    if not password_policy.enabled or password_policy.max_age_days <= 0:
        return None

    if password_changed_at is None:
        return -1  # Already expired (no recorded change)

    if current_time is None:
        current_time = datetime.now(UTC)

    # Ensure timezone-aware comparison
    if password_changed_at.tzinfo is None:
        password_changed_at = password_changed_at.replace(tzinfo=UTC)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=UTC)

    expiration_date = password_changed_at + timedelta(days=password_policy.max_age_days)
    delta = expiration_date - current_time
    return delta.days
