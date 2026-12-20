"""Add service accounts and scoped, revocable service tokens (issue #1393).

Why
---
External programs (an STT client, an ingest integration) need a machine credential that can
do less than a person: a few scopes, a mandatory expiry, revocation on the very next request,
per-token limits. A service account is a ``user`` row with ``auth_type = 'service'`` so that
every existing ownership, tenant and lifecycle rule applies to it unchanged; its credentials
are rows of the new ``service_token`` table, which stores only the SHA-256 digest of the token.

What it does
------------
* Widens ``ck_user_auth_type_valid`` and ``ck_user_invitation_auth_type_valid`` to admit
  ``'service'`` (drop and re-add, the v383 shape; additive, no row is rewritten).
* Adds ``ck_user_service_account_shape``: a service account has role ``user``, no local
  password, no fallback and no IdP identity, enforced by the database.
* Declares the partial index ``ix_user_service_account_uuid`` (query: the keyset page of
  ``GET /admin/service-accounts``), which the runner builds ``CONCURRENTLY`` after the upgrade
  (``app.db.service_account_indexes``, the v463 pattern), so the revision never blocks writes
  to ``user``.
* Creates ``service_token`` with its CHECKs (digest shape, scope set, rate and concurrency
  bounds, lifetime at most 366 days) and indexes, each named for its query below.

Affected deployments: all. Community edition: no row is created until a super_admin issues a
service account; nothing changes for existing users.

Detection marker: ``ck_service_token_lifetime`` (created with the table, the last object).

Downgrade refuses while any service account exists, telling the operator to delete them
first; deleting them silently would delete their files with them (the v382 lesson in
``backend/alembic/CLAUDE.md``). With none left it drops the table, the index, the shape CHECK
and re-narrows the two auth-type CHECKs.

Revision ID: v473_add_service_tokens
Revises: v472_add_audit_outbox_line_written
Create Date: 2026-12-04
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "v473_add_service_tokens"
down_revision = "v472_add_audit_outbox_line_written"
branch_labels = None
depends_on = None

#: Frozen copy of ``app.core.auth_types.DB_ADMITTED_AUTH_TYPES`` at this revision
#: (``tests/unit/auth/test_auth_type_allowlist_single_source.py`` pins the newest setter to it).
#: ``UPGRADE_SQL`` spells the same list literally; the consistency test compares the two.
VALID_AUTH_TYPES_SQL = "'local', 'ldap', 'oidc', 'pki', 'proxy', 'saml', 'service'"
PREVIOUS_AUTH_TYPES_SQL = "'local', 'ldap', 'oidc', 'pki', 'proxy', 'saml'"

# Literal SQL (no f-string), so the migration-safety guard reads all of it. The CHECK bodies
# are frozen copies of the single sources in ``app.core``; the consistency test compares them.
# Each CHECK on an existing table is added NOT VALID and then validated, so the ALTER takes
# only a brief ACCESS EXCLUSIVE lock and the scan runs under SHARE UPDATE EXCLUSIVE.
UPGRADE_SQL = """
SET LOCAL lock_timeout = '30s';

ALTER TABLE "user" DROP CONSTRAINT IF EXISTS ck_user_auth_type_valid;
ALTER TABLE "user" ADD CONSTRAINT ck_user_auth_type_valid
    CHECK (auth_type IN ('local', 'ldap', 'oidc', 'pki', 'proxy', 'saml', 'service')) NOT VALID;
ALTER TABLE "user" VALIDATE CONSTRAINT ck_user_auth_type_valid;

ALTER TABLE user_invitation DROP CONSTRAINT IF EXISTS ck_user_invitation_auth_type_valid;
ALTER TABLE user_invitation ADD CONSTRAINT ck_user_invitation_auth_type_valid
    CHECK (auth_type IN ('local', 'ldap', 'oidc', 'pki', 'proxy', 'saml', 'service')) NOT VALID;
ALTER TABLE user_invitation VALIDATE CONSTRAINT ck_user_invitation_auth_type_valid;

ALTER TABLE "user" DROP CONSTRAINT IF EXISTS ck_user_service_account_shape;
ALTER TABLE "user" ADD CONSTRAINT ck_user_service_account_shape
    CHECK (auth_type <> 'service' OR (role = 'user'
        AND hashed_password = '!EXTERNAL_AUTH_NO_LOCAL_PASSWORD!'
        AND allow_local_fallback = false AND ldap_uid IS NULL AND oidc_subject IS NULL
        AND saml_subject IS NULL AND pki_subject_dn IS NULL AND external_id IS NULL
        AND external_org_id IS NULL)) NOT VALID;
ALTER TABLE "user" VALIDATE CONSTRAINT ck_user_service_account_shape;

-- ix_user_service_account_uuid (query: the keyset page of GET /admin/service-accounts) is
-- built CONCURRENTLY by the runner after the upgrade (app.db.service_account_indexes), not here.

CREATE TABLE IF NOT EXISTS service_token (
    id BIGINT GENERATED ALWAYS AS IDENTITY CONSTRAINT service_token_pkey PRIMARY KEY,
    uuid UUID NOT NULL,
    owner_user_id INTEGER NOT NULL CONSTRAINT service_token_owner_user_id_fkey REFERENCES "user"(id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL,
    secret_hash CHAR(64) NOT NULL,
    scopes TEXT[] NOT NULL,
    rate_limit_per_minute INTEGER NOT NULL,
    max_concurrent_jobs INTEGER NOT NULL,
    created_by INTEGER CONSTRAINT service_token_created_by_fkey REFERENCES "user"(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_used_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    revoked_by INTEGER CONSTRAINT service_token_revoked_by_fkey REFERENCES "user"(id) ON DELETE SET NULL,
    replaced_by_id BIGINT CONSTRAINT service_token_replaced_by_id_fkey REFERENCES service_token(id) ON DELETE SET NULL,
    CONSTRAINT ck_service_token_secret_hash CHECK (secret_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_service_token_scopes CHECK (cardinality(scopes) >= 1
        AND scopes <@ ARRAY['media:submit','media:read','media:delete']::text[]),
    CONSTRAINT ck_service_token_rate_limit CHECK (rate_limit_per_minute BETWEEN 1 AND 6000),
    CONSTRAINT ck_service_token_concurrency CHECK (max_concurrent_jobs BETWEEN 1 AND 50),
    CONSTRAINT ck_service_token_lifetime
        CHECK (expires_at > created_at AND expires_at <= created_at + INTERVAL '366 days')
);

-- Query: the per-request lookup by public id (get_token_with_owner); revoke/rotate by UUID.
CREATE UNIQUE INDEX IF NOT EXISTS uq_service_token_uuid ON service_token (uuid);
-- Query: one account's token list (keyset, uuid DESC), the per-account summary
-- (owner_user_id = ANY of a list of ids), and the FK cascade on account delete.
CREATE INDEX IF NOT EXISTS ix_service_token_owner_uuid
    ON service_token (owner_user_id, uuid DESC);
-- Queries: the ON DELETE SET NULL lookups when a user row is deleted.
CREATE INDEX IF NOT EXISTS ix_service_token_created_by
    ON service_token (created_by) WHERE created_by IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_service_token_revoked_by
    ON service_token (revoked_by) WHERE revoked_by IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_service_token_replaced_by
    ON service_token (replaced_by_id) WHERE replaced_by_id IS NOT NULL;
"""

DOWNGRADE_SQL = f"""
SET LOCAL lock_timeout = '30s';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM "user" WHERE auth_type = 'service') THEN
        RAISE EXCEPTION 'v473 downgrade refused: service accounts exist. Delete them '
            '(Settings > Users, or DELETE /api/admin/users/{{uuid}}) before downgrading; '
            'this migration will not delete accounts or their files.';
    END IF;
END $$;

DROP TABLE IF EXISTS service_token;
DROP INDEX IF EXISTS ix_user_service_account_uuid;
ALTER TABLE "user" DROP CONSTRAINT IF EXISTS ck_user_service_account_shape;

ALTER TABLE "user" DROP CONSTRAINT IF EXISTS ck_user_auth_type_valid;
ALTER TABLE "user" ADD CONSTRAINT ck_user_auth_type_valid
    CHECK (auth_type IN ({PREVIOUS_AUTH_TYPES_SQL}));

ALTER TABLE user_invitation DROP CONSTRAINT IF EXISTS ck_user_invitation_auth_type_valid;
ALTER TABLE user_invitation ADD CONSTRAINT ck_user_invitation_auth_type_valid
    CHECK (auth_type IN ({PREVIOUS_AUTH_TYPES_SQL}));
"""


def upgrade() -> None:
    """Apply this revision."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Revert this revision."""
    op.execute(DOWNGRADE_SQL)
