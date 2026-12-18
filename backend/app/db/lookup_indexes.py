"""Indexes on ``user`` for the account lookups of ``services/user_queries``; built concurrently.

The plan tests of ``tests/unit/accounts/test_user_query_plans.py`` proved both missing: each lookup read
the whole directory (20,052 accounts in the plan world) for one row. No revision, like
``list_indexes.py``: they add no column or constraint for a detection rung to key on, and
``migrations._retry_concurrent_indexes`` builds them on every start until they exist.

The ``lower(email)`` index is also the database's guarantee that an identity email names one
account whatever its case (audit D9, ``app.utils.identity_email``), so it is UNIQUE where it can
be. Revision v502 lowered every stored address it could; two accounts it found differing only
in case were left as they were, and a unique index cannot be built over them. So
:func:`ensure_email_index` builds ``uq_user_lower_email`` when no such pair exists and then
drops the plain ``ix_user_lower_email``; while a pair exists it keeps (or builds) the plain one,
so the lookups stay indexed, and logs an ERROR on every start naming the count.

Docs: https://www.postgresql.org/docs/17/indexes-expressional.html (an index on
``lower(email)`` serves ``WHERE lower(email) = ...``; the expression must match exactly; a
unique expression index is how the docs enforce case-insensitive uniqueness),
https://www.postgresql.org/docs/17/indexes-partial.html.
"""

from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.core.constants.auth import EMAIL_CASE_RECORD_KEY
from app.db import concurrent_indexes
from app.db.concurrent_indexes import IndexSpec

logger = logging.getLogger(__name__)

#: Case-insensitive identity-email lookups (``app.auth.identity_email_queries``), and the
#: uniqueness of an address whatever its case.
USER_LOWER_EMAIL_UNIQUE = IndexSpec("uq_user_lower_email", "user", ("(lower(email))",), unique=True)

#: The same lookups while legacy accounts differ only in case (no unique index possible).
USER_LOWER_EMAIL = IndexSpec("ix_user_lower_email", "user", ("(lower(email))",))

#: ``get_first_super_admin`` (the SCIM group fallback owner): the lowest id among a handful of
#: rows. Partial, so it holds only the super admins.
USER_SUPER_ADMIN = IndexSpec(
    "ix_user_super_admin_id", "user", ("id",), where="role = 'super_admin'"
)

USER_LOOKUP_INDEXES = (USER_SUPER_ADMIN,)

_CASE_COLLISIONS_SQL = text(
    "SELECT count(*) AS groups, coalesce(sum(n), 0) AS accounts FROM ("
    '  SELECT count(*) AS n FROM "user" GROUP BY lower(btrim(email)) HAVING count(*) > 1'
    ") AS g"
)


def email_case_collisions(conn: Connection) -> tuple[int, int]:
    """``(addresses, accounts)``: addresses held by more than one account, ignoring case.

    Grouped by ``lower(btrim(email))``, the form the application stores and revision v502 groups
    by, so a pair that differs only in case or surrounding space is one address here too.
    """
    groups, accounts = conn.execute(_CASE_COLLISIONS_SQL).one()
    return int(groups), int(accounts)


def ensure_email_index(conn: Connection) -> dict[str, str]:
    """Build the unique ``lower(email)`` index if no case collision exists, else the plain one.

    ``conn`` must be an AUTOCOMMIT connection. Never raises on a database problem.

    Returns:
        ``{index_name: "exists" | "built" | "skipped" | "failed" | "dropped"}``.
    """
    try:
        groups, accounts = email_case_collisions(conn)
    except DBAPIError:
        logger.error("Could not count email case collisions; startup continues", exc_info=True)
        return {USER_LOWER_EMAIL_UNIQUE.name: "failed"}
    if groups:
        logger.error(
            "Not building %s: %d email address(es) are held by %d accounts that differ only "
            "in case (left by revision v502; see system_settings %r). Sign-in resolves each "
            "address to the account "
            "stored with the lower-case spelling, else the oldest. An administrator resolves "
            "them by renaming or deleting one account of each pair; the index is built on the "
            "next start.",
            USER_LOWER_EMAIL_UNIQUE.name,
            groups,
            accounts,
            EMAIL_CASE_RECORD_KEY,
        )
        return {
            USER_LOWER_EMAIL_UNIQUE.name: "skipped",
            **concurrent_indexes.ensure_concurrently(conn, [USER_LOWER_EMAIL]),
        }
    outcome = concurrent_indexes.ensure_concurrently(conn, [USER_LOWER_EMAIL_UNIQUE])
    if outcome[USER_LOWER_EMAIL_UNIQUE.name] in ("exists", "built"):
        outcome[USER_LOWER_EMAIL.name] = _drop_superseded(conn)
    return outcome


def _drop_superseded(conn: Connection) -> str:
    """Drop the plain ``lower(email)`` index once the unique one serves the same lookups."""
    present = concurrent_indexes.index_names(
        conn, USER_LOWER_EMAIL.table, [USER_LOWER_EMAIL.name], valid=True
    ) | concurrent_indexes.index_names(
        conn, USER_LOWER_EMAIL.table, [USER_LOWER_EMAIL.name], valid=False
    )
    if not present:
        return "absent"
    try:
        conn.execute(
            text(f"SET lock_timeout = '{int(concurrent_indexes.BUILD_LOCK_TIMEOUT_SECONDS)}s'")
        )
        conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {USER_LOWER_EMAIL.name}"))
        return "dropped"
    except DBAPIError:
        logger.error("Could not drop %s; retried next start", USER_LOWER_EMAIL.name, exc_info=True)
        return "failed"
    finally:
        try:
            conn.execute(text("RESET lock_timeout"))
        except DBAPIError:
            logger.error("Could not reset lock_timeout", exc_info=True)
