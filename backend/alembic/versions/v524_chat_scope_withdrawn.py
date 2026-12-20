"""A chat scope an erasure emptied is marked withdrawn, and stored scope uuids are lower case (#1213).

Why
---
A GDPR erasure now removes the erased recording from every conversation and project scope that
named it. A scope with no recording left reads as "everything the caller can access", which
would widen a chat that was about one person's recording to the whole library. The two nullable
``scope_withdrawn_at`` columns carry the difference: set when the erasure took the last pick, so
the scope answers 409 ``chat_scope_unavailable`` until the user chooses a new one (a scope PATCH
clears it).

The erasure finds the scopes by an exact JSONB match on the lower-case uuid text
(``context->'file_uuids' ?| ...``, served by a GIN index). ``ChatScope`` used to accept an
upper-case uuid and stored it as written, so this revision lower-cases the recording uuids already
stored; the schema now lower-cases on the way in. Collection uuids are not matched by an erasure
and keep their spelling.

What
----
One ``UPDATE`` per table, restricted to the rows whose stored recording list holds an upper-case
letter (a re-run touches nothing), then two ``ADD COLUMN IF NOT EXISTS`` (nullable, no default: a
metadata-only change on PostgreSQL). The updates come FIRST on purpose: ``ALTER TABLE`` holds
ACCESS EXCLUSIVE until the migration commits, so a full-scan update after it would block every
chat read for the length of the scan. The two GIN expression indexes the erasure reads through are
NOT built here: ``app.db.chat_indexes.CHAT_SCOPE_INDEXES`` lists them and the startup runner
builds them with ``CREATE INDEX CONCURRENTLY`` after the upgrade, the way ``list_indexes.py``
does, so a build never blocks chat writes.

Detection: keyed on ``chat_project.scope_withdrawn_at``, the last object the revision creates.

Downgrade
---------
Drops both columns and both indexes. The lower-cased uuids stay lower case (the same
recordings, harmlessly).

Revision ID: v524_chat_scope_withdrawn
Revises: v504_public_ids_and_list_paging
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v524_chat_scope_withdrawn"
down_revision = "v504_public_ids_and_list_paging"
branch_labels = None
depends_on = None

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
UPDATE chat_conversation
SET context = jsonb_set(
    context,
    '{file_uuids}',
    (SELECT COALESCE(jsonb_agg(to_jsonb(lower(e.value)) ORDER BY e.ord), '[]'::jsonb)
     FROM jsonb_array_elements_text(context->'file_uuids') WITH ORDINALITY AS e(value, ord))
)
WHERE jsonb_typeof(context->'file_uuids') = 'array'
  AND (context->'file_uuids')::text ~ '[A-F]';
UPDATE chat_project
SET scope = jsonb_set(
    scope,
    '{file_uuids}',
    (SELECT COALESCE(jsonb_agg(to_jsonb(lower(e.value)) ORDER BY e.ord), '[]'::jsonb)
     FROM jsonb_array_elements_text(scope->'file_uuids') WITH ORDINALITY AS e(value, ord))
)
WHERE jsonb_typeof(scope->'file_uuids') = 'array'
  AND (scope->'file_uuids')::text ~ '[A-F]';
ALTER TABLE chat_conversation ADD COLUMN IF NOT EXISTS scope_withdrawn_at TIMESTAMPTZ;
ALTER TABLE chat_project ADD COLUMN IF NOT EXISTS scope_withdrawn_at TIMESTAMPTZ;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
DROP INDEX IF EXISTS ix_chat_project_scope_files;
DROP INDEX IF EXISTS ix_chat_conversation_scope_files;
ALTER TABLE chat_project DROP COLUMN IF EXISTS scope_withdrawn_at;
ALTER TABLE chat_conversation DROP COLUMN IF EXISTS scope_withdrawn_at;
"""


def upgrade() -> None:
    """Add the withdrawn markers and lower-case the stored recording uuids."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the withdrawn markers and their indexes."""
    op.execute(DOWNGRADE_SQL)
