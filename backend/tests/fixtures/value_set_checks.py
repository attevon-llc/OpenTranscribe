"""Find the CHECK constraints that enumerate one column's admitted values.

The v380/v387 bug shape: ``user.auth_type`` (and later ``user.role``) carried TWO
CHECKs listing the same value set, so a widening migration reached one and the other
went on refusing the new value at every login of the new kind. The rule those tests
pin is "one value-set CHECK per column".

A cross-column invariant that *mentions* the column is a different thing and must not
count: ``ck_user_service_account_shape`` (v473) says a ``service`` account has role
``user``; it never lists the column's admitted values, and widening either column
leaves it untouched. Postgres renders an ``IN (...)`` list as ``col = ANY (ARRAY[...])``
(``(col)::text = ANY`` on a varchar column), which is the shape matched here.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection


def value_set_check_names(conn: Connection, table: str, column: str) -> list[str]:
    """Names of the CHECKs on ``table`` whose body is an ``IN`` list on ``column``."""
    pattern = rf"\(?\m{column}\M\)?(::[a-z ]+)? = ANY"
    return list(
        conn.execute(
            text(
                "SELECT c.conname FROM pg_constraint c JOIN pg_class t ON c.conrelid = t.oid "
                "WHERE t.relname = :table AND c.contype = 'c' "
                "AND pg_get_constraintdef(c.oid) ~ :pattern "
                "ORDER BY c.conname"
            ),
            {"table": table, "pattern": pattern},
        )
        .scalars()
        .all()
    )
