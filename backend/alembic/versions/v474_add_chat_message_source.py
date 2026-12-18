"""Record which recordings each chat answer drew on, and what became of it (issue #1213).

Why
---
An assistant answer paraphrases the recordings retrieval offered it. Until now only the CITED
excerpts survived the turn (``chat_message.citations``), and those are scrubbed when the file is
destroyed, so once a recording was deleted nothing linked it to the answers derived from it. An
erasure under GDPR Art. 17 must reach those derived copies (Art. 17(2)), and an ordinary delete
should at least say the answer's source is gone.

``chat_message_source`` holds one row per (message, recording): ``cited`` true for a recording
the answer cited, false for one only offered to the model. Integer keys only; nothing here goes
on the wire. ``media_file_id`` is ``ON DELETE SET NULL``: a row left with NULL is the signal that
a source was destroyed, which the daily ``chat.retention_sweep`` uses to mark any answer a
destroy reached without going through the policy hook.

``chat_message.source_state`` (``source_deleted`` | ``withdrawn``, NULL = normal) and
``source_state_at`` record the outcome. The policy itself (ordinary delete marks, erasure
withdraws, takedown hides at read time) is ``services/chat/derived_message_policy.py``.

Backfill: from the persisted citations ONLY. Excerpts offered but not cited were never stored,
so answers written before this revision are linked to the recordings they cited and to nothing
else; exact provenance cannot be reconstructed. A citation whose ``file_uuid`` is malformed or
names no row is skipped (the same UUID guard ``scrub_orphaned_citations`` uses). The backfill is
one set-based INSERT; ``ON CONFLICT DO NOTHING`` keeps a re-run idempotent.

Indexes: ``uq_chat_message_source_message_file`` (its leading ``message_id`` serves the cascade
and every read by message), ``ix_chat_message_source_file`` (partial, the destroy lookup) and
``ix_chat_message_source_orphan`` (partial, the sweep).

Detection marker: ``ck_chat_message_source_state``, created last. It is added ``NOT VALID`` and
then validated, so the scan of ``chat_message`` runs under a lock that does not block writes.

The downgrade drops the table and the two columns: provenance and the marks are lost, the
answers' text is not (a withdrawn answer was already emptied and stays so).

Revision ID: v474_add_chat_message_source
Revises: v473_add_service_tokens
Create Date: 2026-12-04
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v474_add_chat_message_source"
down_revision = "v473_add_service_tokens"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
CREATE TABLE IF NOT EXISTS chat_message_source (
    id BIGINT GENERATED ALWAYS AS IDENTITY,
    message_id BIGINT NOT NULL,
    media_file_id INTEGER NULL,
    cited BOOLEAN NOT NULL,
    CONSTRAINT chat_message_source_pkey PRIMARY KEY (id),
    CONSTRAINT chat_message_source_message_id_fkey FOREIGN KEY (message_id)
        REFERENCES chat_message(id) ON DELETE CASCADE,
    CONSTRAINT chat_message_source_media_file_id_fkey FOREIGN KEY (media_file_id)
        REFERENCES media_file(id) ON DELETE SET NULL,
    CONSTRAINT uq_chat_message_source_message_file UNIQUE (message_id, media_file_id)
);
CREATE INDEX IF NOT EXISTS ix_chat_message_source_file
    ON chat_message_source (media_file_id) WHERE media_file_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_chat_message_source_orphan
    ON chat_message_source (message_id) WHERE media_file_id IS NULL;
ALTER TABLE chat_message ADD COLUMN IF NOT EXISTS source_state VARCHAR(16) NULL;
ALTER TABLE chat_message ADD COLUMN IF NOT EXISTS source_state_at TIMESTAMPTZ NULL;
INSERT INTO chat_message_source (message_id, media_file_id, cited)
SELECT DISTINCT m.id, f.id, true
FROM chat_message m
CROSS JOIN LATERAL jsonb_array_elements(m.citations) AS c
JOIN media_file f
  ON f.uuid = CASE WHEN (c.value ->> 'file_uuid') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                   THEN (c.value ->> 'file_uuid')::uuid END
WHERE jsonb_typeof(m.citations) = 'array'
ON CONFLICT (message_id, media_file_id) DO NOTHING;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_chat_message_source_state'
    ) THEN
        ALTER TABLE chat_message ADD CONSTRAINT ck_chat_message_source_state
            CHECK (source_state IS NULL OR source_state IN ('source_deleted', 'withdrawn'))
            NOT VALID;
    END IF;
END $$;
ALTER TABLE chat_message VALIDATE CONSTRAINT ck_chat_message_source_state;
"""

DOWNGRADE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE chat_message DROP CONSTRAINT IF EXISTS ck_chat_message_source_state;
ALTER TABLE chat_message DROP COLUMN IF EXISTS source_state_at;
ALTER TABLE chat_message DROP COLUMN IF EXISTS source_state;
DROP TABLE IF EXISTS chat_message_source;
"""


def upgrade() -> None:
    """Apply this revision."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Revert this revision."""
    op.execute(DOWNGRADE_SQL)
