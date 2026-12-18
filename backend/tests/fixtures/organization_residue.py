"""Session preflight: refuse a database that already holds active organizations.

With ``TENANCY_MODE=auto`` (the default) one active ``organization`` row makes the deployment
multi-tenant, and then every single-tenant admin bypass is refused: the whole admin API and every
"an admin can read another user's file" test answers 403/404. When a killed integration run left
two ``e2e-delres-*`` organizations on the dev database that was 135 failures spread over 60 files,
none of which named the cause. ``tests/integration/organization_count_guard.py`` only compares the
count before and after a session, so residue that was there at the start passed silently.

This check runs once, in the controller, before any test, and fails the whole session with the
rows named and the way out. It is not applicable (one line, run continues) when ``TENANCY_MODE``
is forced, when the database cannot be asked, or when the table does not exist yet.
Override: ``OT_ALLOW_ORGANIZATIONS=<reason>`` for a database that is deliberately multi-tenant.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from typing import Any

EXIT_CODE = 3
ALLOW_VARIABLE = "OT_ALLOW_ORGANIZATIONS"
_MAX_ROWS_NAMED = 10


def active_organizations(engine: Any) -> list[tuple[int, str, str]] | None:
    """``(id, name, created_at)`` of every active organization, or None when it cannot be read."""
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, COALESCE(name, ''), CAST(created_at AS text) "
                    "FROM organization WHERE is_active ORDER BY id"
                )
            ).all()
    except SQLAlchemyError:
        return None
    return [(int(r[0]), str(r[1]), str(r[2])) for r in rows]


def describe(rows: list[tuple[int, str, str]]) -> str:
    named = "; ".join(
        f"id={i} name={name!r} created={created}" for i, name, created in rows[:_MAX_ROWS_NAMED]
    )
    more = f" (+{len(rows) - _MAX_ROWS_NAMED} more)" if len(rows) > _MAX_ROWS_NAMED else ""
    return (
        f"organization-residue: the target database holds {len(rows)} active organization(s): "
        f"{named}{more}. With TENANCY_MODE=auto that makes the deployment multi-tenant, so the "
        "single-tenant admin routes answer 403 and every test that relies on them fails for a "
        "reason that names none of these rows. Remove them (test leftovers: "
        "`scripts/dev/cleanup-test-data.py --execute-unambiguous --planes records`; anything else: "
        f"decide first), or set {ALLOW_VARIABLE}=<reason> for a deliberately multi-tenant database."
    )


def residue_problem(
    engine: Any, tenancy_mode: str, env: Mapping[str, str] | None = None
) -> str | None:
    """The one-line reason the session must not start, else None."""
    env = dict(os.environ if env is None else env)
    if (tenancy_mode or "").strip().lower() != "auto":
        return None
    if env.get(ALLOW_VARIABLE):
        print(f"organization-residue: allowed ({env[ALLOW_VARIABLE]})", file=sys.stderr)
        return None
    rows = active_organizations(engine)
    if rows is None:
        print(
            "organization-residue: not applicable (organization table unreadable)", file=sys.stderr
        )
        return None
    return describe(rows) if rows else None


def run_preflight(env: Mapping[str, str] | None = None) -> str | None:
    """``residue_problem`` against the configured database."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    from app.core.config import settings

    url = make_url(settings.DATABASE_URL)
    connect_args = {"connect_timeout": 5} if url.get_backend_name() == "postgresql" else {}
    engine = create_engine(url, connect_args=connect_args)
    try:
        return residue_problem(engine, settings.TENANCY_MODE, env)
    finally:
        engine.dispose()
