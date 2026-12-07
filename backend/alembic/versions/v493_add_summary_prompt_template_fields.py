"""Note templates: which prompts promise the summary envelope, and what text made a summary (#562).

Why
---
A note template is a ``summary_prompt`` row (``docs/design/v0100_plan.md`` section 10). Two
facts about it had nowhere to live:

* ``envelope_version SMALLINT NULL``: set on a curated prompt that promises the six envelope
  keys (``services/summary_envelope``); NULL on every user-authored prompt, whose output is
  stored as the model wrote it. Nothing is backfilled: no existing row opts in here (the
  built-in prompts are marked by ``initial_data``).
* ``prompt_text_sha256 VARCHAR(64) NULL``: the SHA-256 of ``prompt_text``. A summary records the
  digest of the text that produced it, and a different digest on the row now means the template
  was edited after the summary was made (decision D10: disclose, never regenerate silently).
  The ORM keeps it in step on every write; this revision stamps the rows that exist.

Both columns are nullable with no default, so adding them rewrites nothing; the backfill touches
only ``summary_prompt``, a table of a few dozen rows. The digest is computed by the database
(``sha256(bytea)``, PostgreSQL 11+: the same bytes ``hashlib`` hashes for UTF-8 text).

Detection marker: ``ck_summary_prompt_text_sha256``, created last. ``ck_summary_prompt_envelope_version``
keeps a version a positive number.

The downgrade drops both CHECKs and both columns, which DISCARDS the recorded digests and the
envelope opt-ins.

Revision ID: v493_add_summary_prompt_template_fields
Revises: v486_drop_removed_feature_leftovers
Create Date: 2026-12-07
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v493_add_summary_prompt_template_fields"
down_revision = "v486_drop_removed_feature_leftovers"
branch_labels = None
depends_on = None

#: Module-level so the consistency test can replay the real statements.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE summary_prompt ADD COLUMN IF NOT EXISTS envelope_version SMALLINT NULL;
ALTER TABLE summary_prompt ADD COLUMN IF NOT EXISTS prompt_text_sha256 VARCHAR(64) NULL;
UPDATE summary_prompt
   SET prompt_text_sha256 = encode(sha256(convert_to(prompt_text, 'UTF8')), 'hex')
 WHERE prompt_text_sha256 IS NULL;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_summary_prompt_envelope_version'
    ) THEN
        ALTER TABLE summary_prompt ADD CONSTRAINT ck_summary_prompt_envelope_version
            CHECK (envelope_version IS NULL OR envelope_version >= 1) NOT VALID;
    END IF;
    -- Created last: the detection arm keys on it.
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_summary_prompt_text_sha256'
    ) THEN
        ALTER TABLE summary_prompt ADD CONSTRAINT ck_summary_prompt_text_sha256
            CHECK (prompt_text_sha256 IS NULL
                   OR prompt_text_sha256 ~ '^[0-9a-f]{64}$') NOT VALID;
    END IF;
END $$;
ALTER TABLE summary_prompt VALIDATE CONSTRAINT ck_summary_prompt_envelope_version;
ALTER TABLE summary_prompt VALIDATE CONSTRAINT ck_summary_prompt_text_sha256;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE summary_prompt DROP CONSTRAINT IF EXISTS ck_summary_prompt_text_sha256;
ALTER TABLE summary_prompt DROP CONSTRAINT IF EXISTS ck_summary_prompt_envelope_version;
ALTER TABLE summary_prompt DROP COLUMN IF EXISTS prompt_text_sha256;
ALTER TABLE summary_prompt DROP COLUMN IF EXISTS envelope_version;
"""


def upgrade() -> None:
    """Add the two columns, stamp existing digests, add the CHECKs."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the CHECKs and columns; recorded digests and opt-ins are discarded."""
    op.execute(DOWNGRADE_SQL)
