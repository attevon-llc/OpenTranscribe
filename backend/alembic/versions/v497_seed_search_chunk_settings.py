"""Move the transcript chunk size and overlap from the environment into the settings table (#566).

Why
---
``SEARCH_CHUNK_TARGET_WORDS`` and ``SEARCH_CHUNK_OVERLAP_WORDS`` were environment variables; they
are now admin settings (``system_settings`` ``search.chunk_target_words`` and
``search.chunk_overlap_words``), editable on the search settings page without a restart. The
application no longer reads the environment variables. An operator's ``.env`` line survives an
upgrade, so without this revision a deployment that set ``SEARCH_CHUNK_TARGET_WORDS=300`` would
silently chunk every file indexed from now on at the default 200 into an index whose documents
were built at 300, and nothing would show it.

What
----
Each row is written when it is missing, with the value the environment of the process running the
migration holds (``os.environ``: this revision reads it on purpose, once, and the application
never does), or the shipped default (200 and 40) when the variable is unset or not a usable
number. A usable pair is a target of 50 to 1000, an overlap of 0 to 200 and an overlap below the
target; a pair that is not one is replaced by the defaults and logged. A row that exists is never
touched, so a re-run after a restore cannot overwrite an administrator's later edit. The rows are
always written, which makes the target row this revision's detection marker.

The downgrade deletes both rows; an older release reads its own environment variables again.

Community edition: same behaviour; nothing here is edition-specific.

Revision ID: v497_seed_search_chunk_settings
Revises: v496_replace_unserved_local_models
Create Date: 2026-12-09
"""

import logging
import os

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "v497_seed_search_chunk_settings"
down_revision = "v496_replace_unserved_local_models"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

#: Mirror ``app.core.constants.search`` (pinned equal by the consistency test): a revision must not
#: import application code that a later release changes.
TARGET_KEY = "search.chunk_target_words"
OVERLAP_KEY = "search.chunk_overlap_words"
DEFAULT_TARGET = 200
DEFAULT_OVERLAP = 40
TARGET_RANGE = (50, 1000)
OVERLAP_RANGE = (0, 200)


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name)
    try:
        return int(raw) if raw is not None and raw.strip() else None
    except ValueError:
        return None


def seed_values(environ_target: int | None, environ_overlap: int | None) -> tuple[int, int]:
    """The pair to store: the environment's when it is usable, else the shipped defaults."""
    target = DEFAULT_TARGET if environ_target is None else environ_target
    overlap = DEFAULT_OVERLAP if environ_overlap is None else environ_overlap
    usable = (
        TARGET_RANGE[0] <= target <= TARGET_RANGE[1]
        and OVERLAP_RANGE[0] <= overlap <= OVERLAP_RANGE[1]
        and overlap < target
    )
    if not usable:
        logger.warning(
            "SEARCH_CHUNK_TARGET_WORDS=%s / SEARCH_CHUNK_OVERLAP_WORDS=%s is not a usable "
            "pair; storing the defaults %s / %s",
            environ_target,
            environ_overlap,
            DEFAULT_TARGET,
            DEFAULT_OVERLAP,
        )
        return DEFAULT_TARGET, DEFAULT_OVERLAP
    return target, overlap


def seed_settings(conn) -> None:
    """Write each missing chunk-size row from the environment, else from the defaults."""
    target, overlap = seed_values(
        _env_int("SEARCH_CHUNK_TARGET_WORDS"), _env_int("SEARCH_CHUNK_OVERLAP_WORDS")
    )
    for key, value, description in (
        (TARGET_KEY, target, "Transcript chunk size for search and RAG, in words"),
        (OVERLAP_KEY, overlap, "Words shared between the pieces of a long speaker turn"),
    ):
        conn.execute(
            sa.text(
                "INSERT INTO system_settings (key, value, description) "
                "VALUES (:k, :v, :d) ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "v": str(value), "d": description},
        )


def remove_settings(conn) -> None:
    """Delete both rows."""
    conn.execute(
        sa.text("DELETE FROM system_settings WHERE key IN (:a, :b)"),
        {"a": TARGET_KEY, "b": OVERLAP_KEY},
    )


def upgrade():
    """Seed the chunk-size settings."""
    seed_settings(op.get_bind())


def downgrade():
    """Remove the chunk-size settings."""
    remove_settings(op.get_bind())
