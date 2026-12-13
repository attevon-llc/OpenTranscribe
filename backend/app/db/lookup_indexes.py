"""Indexes on ``user`` for the account lookups of ``services/user_queries``; built concurrently.

The plan tests of ``tests/unit/test_user_query_plans.py`` proved both missing: each lookup read
the whole directory (20,052 accounts in the plan world) for one row. No revision, like
``list_indexes.py``: they add no column or constraint for a detection rung to key on, and
``migrations._retry_concurrent_indexes`` builds them on every start until they exist.

Docs: https://www.postgresql.org/docs/17/indexes-expressional.html (an index on
``lower(email)`` serves ``WHERE lower(email) = ...``; the expression must match exactly),
https://www.postgresql.org/docs/17/indexes-partial.html.
"""

from __future__ import annotations

from app.db.concurrent_indexes import IndexSpec

#: Case-insensitive email lookups: bulk invitation, password reset, identity edits
#: (``get_user_by_lower_email``, ``get_users_by_lower_emails``, ``find_other_user_by_email_ci``).
#: Not unique: ``email`` is unique as stored, and two stored cases of one address are a data
#: question for an administrator, not something an index build should refuse.
USER_LOWER_EMAIL = IndexSpec("ix_user_lower_email", "user", ("(lower(email))",))

#: ``get_first_super_admin`` (the SCIM group fallback owner): the lowest id among a handful of
#: rows. Partial, so it holds only the super admins.
USER_SUPER_ADMIN = IndexSpec(
    "ix_user_super_admin_id", "user", ("id",), where="role = 'super_admin'"
)

USER_LOOKUP_INDEXES = (USER_LOWER_EMAIL, USER_SUPER_ADMIN)
