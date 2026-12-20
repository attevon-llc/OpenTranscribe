"""The record of who accepted which model licence (v0.8.0, D15).

Why
---
A model published under its own licence (the NVIDIA streaming model) is neither offered nor
loadable until the operator accepted the licence version the engine's manifest pins
(``engine/models/manifest.toml``, ``[sets.<name>.acceptance]``; the version is the sha256 of the
set's pinned licence file). The acceptance happens in a terminal (setup or download script, which
append a line to ``<models>/engine/licences/acceptances.jsonl``) or in the admin UI (which appends
the same line). The engine reads the file; the application imports it into this table so an
administrator can see who accepted what and when, and so the download route can refuse a model
whose current licence has no row.

``line_sha256`` is the SHA-256 of the line as it stands in the file, which makes the import
idempotent (``INSERT ... ON CONFLICT (line_sha256) DO NOTHING``) without trusting any ordering.
``accepted_by_user_uuid`` is a surrogate id with no foreign key: the acceptance is evidence about
a licence, and deleting the account must not delete it.

Indexes, each named for the query it serves (``test_model_licence_acceptance_query_plans``):

* ``ix_model_licence_acceptance_model_version``: is this model's current licence accepted?
* ``ix_model_licence_acceptance_recent``: the admin list, newest first, keyset-paged.

The table is new and empty, so every statement is idempotent and takes no long lock. Downgrade
drops the table, which discards the application's copy only; the file remains the record.

Revision ID: v481_add_model_licence_acceptance
Revises: v480_add_live_sessions
Create Date: 2026-12-06
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v481_add_model_licence_acceptance"
down_revision = "v480_add_live_sessions"
branch_labels = None
depends_on = None

#: Literal SQL so the migration-safety guard reads all of it.
UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS model_licence_acceptance (
    id SERIAL CONSTRAINT model_licence_acceptance_pkey PRIMARY KEY,
    uuid UUID NOT NULL CONSTRAINT model_licence_acceptance_uuid_key UNIQUE,
    model_id TEXT NOT NULL,
    licence_id TEXT NOT NULL,
    licence_sha256 TEXT NOT NULL,
    accepted_at TIMESTAMPTZ NOT NULL,
    accepted_by_kind TEXT NOT NULL,
    accepted_by_user_uuid UUID,
    accepted_by_os_user TEXT,
    accepted_by_host TEXT,
    method TEXT NOT NULL,
    tool_version TEXT NOT NULL,
    line_sha256 TEXT NOT NULL CONSTRAINT model_licence_acceptance_line_sha256_key UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Query: is this model's current licence version accepted (the download gate, the catalog).
CREATE INDEX IF NOT EXISTS ix_model_licence_acceptance_model_version
    ON model_licence_acceptance (model_id, licence_sha256);
-- Query: the admin list, newest first, keyset-paged on (accepted_at, id).
CREATE INDEX IF NOT EXISTS ix_model_licence_acceptance_recent
    ON model_licence_acceptance (accepted_at DESC, id DESC);

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_model_licence_acceptance_sha') THEN
        ALTER TABLE model_licence_acceptance ADD CONSTRAINT ck_model_licence_acceptance_sha
            CHECK (licence_sha256 ~ '^[0-9a-f]{64}$' AND line_sha256 ~ '^[0-9a-f]{64}$');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_model_licence_acceptance_method') THEN
        ALTER TABLE model_licence_acceptance ADD CONSTRAINT ck_model_licence_acceptance_method
            CHECK (method IN ('setup_script', 'download_script', 'flag', 'first_run_ui',
                              'admin_ui'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_model_licence_acceptance_by') THEN
        ALTER TABLE model_licence_acceptance ADD CONSTRAINT ck_model_licence_acceptance_by
            CHECK (accepted_by_kind IN ('os_user', 'app_user')
                   AND (accepted_by_kind = 'app_user') = (accepted_by_user_uuid IS NOT NULL));
    END IF;
END $$;
"""

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS model_licence_acceptance;
"""


def upgrade() -> None:
    """Create the acceptance table."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop the application's copy of the record; the file stays the record."""
    op.execute(DOWNGRADE_SQL)
