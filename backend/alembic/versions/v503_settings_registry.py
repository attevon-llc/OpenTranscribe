"""A seeded default row never hides a ``.env`` value (settings registry, decision D5, contract C8).

Why
---
Settings move from ``.env`` to the admin tier (``app.services.system.settings_registry``). They
resolve the database first, then ``.env``, then the coded default
(``app.services.system.settings_resolver``). A ``system_settings`` row that a revision seeded with
the default would therefore win over a value the user set in ``.env``, and the upgrade would
silently drop that value. This revision removes such rows.

What it does
------------
* For each ``(key, seeded default, env name)`` of ``SEEDED_DEFAULTS``: when the environment sets
  that name to a value other than the seeded default and the row still holds the seeded default,
  the row is deleted and one line is logged. A row an admin changed (any other value) is kept.
  The environment is the migrate process's own (``compose`` passes ``.env`` to it).
* ``SEEDED_DEFAULTS`` lists the registry keys a shipped revision seeded. At v502 there is none:
  the eight revisions that write ``system_settings`` rows (v020, v050, v150, v351, v449, v496,
  v497, v502) seed ``transcription.*``, ``search.embedding_*``, ``search.chunk_*``,
  ``files.retention_*``, ``ai.summary_enabled``, ``asr.local_model`` and record keys, none of
  them a registry key, and no revision seeds ``auth_config``. The list is pinned to the tree by
  ``tests/unit/settings_sources/test_settings_registry.py``, which also refuses any revision that
  seeds a registry key from now on.
* ``system_settings`` ``settings.registry_seed_check`` records JSON ``{"revision", "checked",
  "cleared", "recorded_at"}``. It is written on every upgrade, also when nothing was cleared, and
  is this revision's detection marker (the v496/v502 shape).

No DDL. A re-run finds the record and changes nothing. The downgrade deletes the record; a
deleted seeded row is not restored (its value was the coded default, which still applies when no
``.env`` value is set).

Community edition: same behaviour; nothing here is edition-specific.

Revision ID: v503_settings_registry
Revises: v502_lowercase_user_emails
Create Date: 2026-12-18
"""

import json
import logging
import os
from collections.abc import Iterable
from collections.abc import Mapping

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "v503_settings_registry"
down_revision = "v502_lowercase_user_emails"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

#: ``system_settings`` key of the record (the detection marker).
RECORD_KEY = "settings.registry_seed_check"

#: ``(system_settings key, the value a revision seeded, the env name it moved from)``. Empty at
#: v502: no shipped revision seeded a registry key (pinned by the registry test).
SEEDED_DEFAULTS: tuple[tuple[str, str, str], ...] = ()

RECORD_EXISTS_SQL = "SELECT 1 FROM system_settings WHERE key = :key"

DELETE_SEEDED_SQL = "DELETE FROM system_settings WHERE key = :key AND value = :seeded"

RECORD_SQL = """
    INSERT INTO system_settings (key, value, description)
    VALUES (:key, :value, :description)
    ON CONFLICT (key) DO NOTHING
"""

RECORD_DESCRIPTION = (
    "What the v503 upgrade checked: registry keys whose seeded default row would have hidden a "
    ".env value, and which of those rows it removed. Written once."
)

DELETE_RECORD_SQL = "DELETE FROM system_settings WHERE key = :key"


def _norm(value: str) -> str:
    return value.strip().lower()


def clear_shadowing_seeds(
    conn, seeds: Iterable[tuple[str, str, str]], environ: Mapping[str, str]
) -> list[str]:
    """Delete each seeded row that still holds its default while the environment differs.

    Module-level so the tests run exactly what the upgrade runs.

    Returns:
        The keys whose row was deleted, in ``seeds`` order.
    """
    cleared: list[str] = []
    for key, seeded, env_name in seeds:
        env_value = (environ.get(env_name) or "").strip()
        if not env_value or _norm(env_value) == _norm(seeded):
            continue
        deleted = conn.execute(sa.text(DELETE_SEEDED_SQL), {"key": key, "seeded": seeded})
        if deleted.rowcount:
            cleared.append(key)
            logger.info(
                "v503: removed system_settings %r (the seeded default %r) so %s from .env applies",
                key,
                seeded,
                env_name,
            )
    return cleared


def check_and_record(conn, environ: Mapping[str, str]) -> dict:
    """Clear the shadowing seeds of ``SEEDED_DEFAULTS`` and write the record.

    Returns:
        The record written, or ``{}`` when it already existed.
    """
    if conn.execute(sa.text(RECORD_EXISTS_SQL), {"key": RECORD_KEY}).first() is not None:
        return {}
    cleared = clear_shadowing_seeds(conn, SEEDED_DEFAULTS, environ)
    record = {
        "revision": revision,
        "checked": len(SEEDED_DEFAULTS),
        "cleared": cleared,
        "recorded_at": str(conn.execute(sa.text("SELECT now()")).scalar()),
    }
    conn.execute(
        sa.text(RECORD_SQL),
        {"key": RECORD_KEY, "value": json.dumps(record), "description": RECORD_DESCRIPTION},
    )
    logger.info(
        "v503: checked %d seeded registry key(s), removed %d (recorded in system_settings %r)",
        len(SEEDED_DEFAULTS),
        len(cleared),
        RECORD_KEY,
    )
    return record


def upgrade() -> None:
    """Remove seeded default rows that would hide a ``.env`` value, and record it."""
    check_and_record(op.get_bind(), os.environ)


def drop_record(conn) -> None:
    """Delete the record. Module-level for the consistency test."""
    conn.execute(sa.text(DELETE_RECORD_SQL), {"key": RECORD_KEY})


def downgrade() -> None:
    """Delete the record; removed seeded rows stay removed (their value was the default)."""
    drop_record(op.get_bind())
