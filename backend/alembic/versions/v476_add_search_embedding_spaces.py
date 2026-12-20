"""Add vector spaces and per-tenant space assignment (issue #978 phase 2, lane SM-A).

Why
---
Two embedding models give two vector spaces and a query cannot be compared across them (#437
measured the mixed state at nDCG 0.44 against 0.66 and 0.76 for either clean space). The unit
that is searched together is the tenant (the search phase 2 design notes), so each tenant gets one space: an organization admin picks a model from the platform
allow-list and every document of that tenant is embedded in it. Community edition has no
organizations, so it is one tenant: today's behaviour.

What it does
------------
* ``search_embedding_space``: one row per vector space (``space_key`` unique, ``spec`` the
  ``_meta.embedding`` block of its indices, ``state`` CHECKed).
* ``search_tenant_space``: the space a tenant uses. Two partial unique indexes: one row per
  organization, and exactly ONE personal row (``organization_id`` NULL, enforced by a unique
  expression on ``organization_id IS NULL``). ``generation`` is the compare-and-set token of a
  flip; ``pending_space_id`` is the target of a running move.
* ``search_index_run`` (v475) gains ``organization_id``, ``source_space_id`` and
  ``target_space_id``: the run table is extended, not duplicated. A ``tenant_move`` must name
  its target space (a CHECK); a NULL organization is the personal scope.
* Seed: the ``search.embedding_model`` setting becomes the personal row and its space, so the
  space the live index already holds is a named space on upgrade. It is the only source of
  truth afterwards; readers move to the repository.

No index is added on the three new ``search_index_run`` columns: the table holds one row per
rebuild, no query filters on them yet, and a plain ``CREATE INDEX`` on an existing table is what
the migration-safety guard refuses. The lane that adds the first such query (SM-C's per-tenant
run history) adds its index with it.

``media_file (organization_id, language)`` is not added: ``media_file.organization_id`` is
already indexed, and ``language_mix`` (a GROUP BY over one tenant's rows) plans as an index scan
on it, which the query-plan test pins.

Affected deployments: all. Community edition gets the personal row only.

Detection marker: ``fk_search_index_run_target_space``, the last constraint created.

Downgrade drops the added columns and both tables. That forgets which space each tenant uses
(the indices and aliases are untouched); re-running the upgrade seeds the personal row again
from ``search.embedding_model`` and an admin re-picks any organization's model.

Revision ID: v476_add_search_embedding_spaces
Revises: v475_add_search_index_run
Create Date: 2026-12-05
"""

import hashlib
import json
import re

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "v476_add_search_embedding_spaces"
down_revision = "v475_add_search_index_run"
branch_labels = None
depends_on = None

# Literal SQL so the migration-safety guard reads all of it. The CHECK bodies are frozen copies
# of ``app.models.search_embedding_space`` / ``search_index_run``; the consistency test compares.
CREATE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS search_embedding_space (
    id BIGINT GENERATED ALWAYS AS IDENTITY CONSTRAINT search_embedding_space_pkey PRIMARY KEY,
    uuid UUID NOT NULL,
    space_key VARCHAR(160) NOT NULL,
    spec JSONB NOT NULL,
    state VARCHAR(16) NOT NULL DEFAULT 'building',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    retired_at TIMESTAMPTZ,
    CONSTRAINT ck_search_embedding_space_spec CHECK (jsonb_typeof(spec) = 'object'),
    CONSTRAINT ck_search_embedding_space_state CHECK (state IN ('building', 'live', 'retiring',
        'retired'))
);
-- Query: one space by public id.
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_embedding_space_uuid ON search_embedding_space (uuid);
-- Query: one space by key (the registry and the move planner).
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_embedding_space_key
    ON search_embedding_space (space_key);
-- Query: the live spaces (``spaces_live``), bounded by SEARCH_EMBEDDING_MAX_SPACES.
CREATE INDEX IF NOT EXISTS ix_search_embedding_space_live
    ON search_embedding_space (id) WHERE state = 'live';

CREATE TABLE IF NOT EXISTS search_tenant_space (
    id BIGINT GENERATED ALWAYS AS IDENTITY CONSTRAINT search_tenant_space_pkey PRIMARY KEY,
    uuid UUID NOT NULL,
    organization_id INTEGER,
    space_id BIGINT NOT NULL,
    pending_space_id BIGINT,
    generation INTEGER NOT NULL DEFAULT 0,
    updated_by_user_id INTEGER,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_search_tenant_space_org FOREIGN KEY (organization_id)
        REFERENCES organization (id) ON DELETE CASCADE,
    CONSTRAINT fk_search_tenant_space_space FOREIGN KEY (space_id)
        REFERENCES search_embedding_space (id),
    CONSTRAINT fk_search_tenant_space_pending FOREIGN KEY (pending_space_id)
        REFERENCES search_embedding_space (id),
    CONSTRAINT fk_search_tenant_space_updated_by FOREIGN KEY (updated_by_user_id)
        REFERENCES "user" (id) ON DELETE SET NULL,
    CONSTRAINT ck_search_tenant_space_pending
        CHECK (pending_space_id IS NULL OR pending_space_id <> space_id),
    CONSTRAINT ck_search_tenant_space_generation CHECK (generation >= 0)
);
-- Query: one tenant by public id.
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_tenant_space_uuid ON search_tenant_space (uuid);
-- Query: an organization's space; also the one-row-per-organization rule.
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_tenant_space_org
    ON search_tenant_space (organization_id) WHERE organization_id IS NOT NULL;
-- Query: the personal scope's space; also the exactly-one-personal-row rule.
CREATE UNIQUE INDEX IF NOT EXISTS uq_search_tenant_space_personal
    ON search_tenant_space ((organization_id IS NULL)) WHERE organization_id IS NULL;
-- Query: the tenants of one space (is a retiring space still used?).
CREATE INDEX IF NOT EXISTS ix_search_tenant_space_space ON search_tenant_space (space_id);
-- Query: the tenants with a move pending.
CREATE INDEX IF NOT EXISTS ix_search_tenant_space_pending
    ON search_tenant_space (pending_space_id) WHERE pending_space_id IS NOT NULL;
-- Query: the ON DELETE SET NULL lookup on "user".
CREATE INDEX IF NOT EXISTS ix_search_tenant_space_updated_by
    ON search_tenant_space (updated_by_user_id) WHERE updated_by_user_id IS NOT NULL;
"""

# search_index_run is small (one row per rebuild); every constraint is added NOT VALID and then
# validated, so nothing holds a long lock. The last one is the detection marker.
EXTEND_RUN_SQL = """
ALTER TABLE search_index_run ADD COLUMN IF NOT EXISTS organization_id INTEGER;
ALTER TABLE search_index_run ADD COLUMN IF NOT EXISTS source_space_id BIGINT;
ALTER TABLE search_index_run ADD COLUMN IF NOT EXISTS target_space_id BIGINT;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'ck_search_index_run_tenant_move'
                     AND conrelid = 'search_index_run'::regclass) THEN
        ALTER TABLE search_index_run ADD CONSTRAINT ck_search_index_run_tenant_move
            CHECK (kind <> 'tenant_move' OR target_space_id IS NOT NULL) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'fk_search_index_run_organization'
                     AND conrelid = 'search_index_run'::regclass) THEN
        ALTER TABLE search_index_run ADD CONSTRAINT fk_search_index_run_organization
            FOREIGN KEY (organization_id) REFERENCES organization (id) ON DELETE SET NULL
            NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'fk_search_index_run_source_space'
                     AND conrelid = 'search_index_run'::regclass) THEN
        ALTER TABLE search_index_run ADD CONSTRAINT fk_search_index_run_source_space
            FOREIGN KEY (source_space_id) REFERENCES search_embedding_space (id)
            ON DELETE SET NULL NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'fk_search_index_run_target_space'
                     AND conrelid = 'search_index_run'::regclass) THEN
        ALTER TABLE search_index_run ADD CONSTRAINT fk_search_index_run_target_space
            FOREIGN KEY (target_space_id) REFERENCES search_embedding_space (id)
            ON DELETE SET NULL NOT VALID;
    END IF;
END $$;
ALTER TABLE search_index_run VALIDATE CONSTRAINT ck_search_index_run_tenant_move;
ALTER TABLE search_index_run VALIDATE CONSTRAINT fk_search_index_run_organization;
ALTER TABLE search_index_run VALIDATE CONSTRAINT fk_search_index_run_source_space;
ALTER TABLE search_index_run VALIDATE CONSTRAINT fk_search_index_run_target_space;
"""

SEED_SPACE_SQL = """
INSERT INTO search_embedding_space (uuid, space_key, spec, state)
VALUES (gen_random_uuid(), :space_key, CAST(:spec AS jsonb), 'live')
ON CONFLICT (space_key) DO NOTHING
"""

SEED_PERSONAL_SQL = """
INSERT INTO search_tenant_space (uuid, space_id)
SELECT gen_random_uuid(), s.id
FROM search_embedding_space s
WHERE s.space_key = :space_key
  AND NOT EXISTS (SELECT 1 FROM search_tenant_space WHERE organization_id IS NULL)
"""

DOWNGRADE_SQL = """
ALTER TABLE search_index_run DROP CONSTRAINT IF EXISTS fk_search_index_run_target_space;
ALTER TABLE search_index_run DROP CONSTRAINT IF EXISTS fk_search_index_run_source_space;
ALTER TABLE search_index_run DROP CONSTRAINT IF EXISTS fk_search_index_run_organization;
ALTER TABLE search_index_run DROP CONSTRAINT IF EXISTS ck_search_index_run_tenant_move;
ALTER TABLE search_index_run DROP COLUMN IF EXISTS target_space_id;
ALTER TABLE search_index_run DROP COLUMN IF EXISTS source_space_id;
ALTER TABLE search_index_run DROP COLUMN IF EXISTS organization_id;
DROP TABLE IF EXISTS search_tenant_space;
DROP TABLE IF EXISTS search_embedding_space;
"""

# --- The seed, frozen. A copy of app.services.embeddings.space for the default provider: the
# --- consistency test asserts it produces the same key as the application for the same model.
_DEFAULT_MODEL = "huggingface/sentence-transformers/all-MiniLM-L6-v2"
_DEFAULT_DIMENSION = 384
_WINDOW_TOKENS = 128
_SPACE_TYPE = "cosinesimil"


def seed_space(setting_model: str | None, setting_dimension: str | None) -> tuple[str, dict]:
    """The ``(space_key, spec)`` the ``search.embedding_model`` setting seeds."""
    catalog_name = setting_model or _DEFAULT_MODEL
    if "/" not in catalog_name:
        catalog_name = f"huggingface/sentence-transformers/{catalog_name}"
    model = catalog_name.removeprefix("huggingface/")
    try:
        dimension = int(setting_dimension) if setting_dimension else _DEFAULT_DIMENSION
    except ValueError:
        dimension = _DEFAULT_DIMENSION
    identity = {
        "model": model,
        "revision": None,
        "dimension": dimension,
        "window_tokens": _WINDOW_TOKENS,
        "space_type": _SPACE_TYPE,
        "tokenizer_sha256": None,
        "dtype_class": "fp32",
    }
    fingerprint = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    slug = re.sub(r"[^a-z0-9]+", "-", model.rsplit("/", 1)[-1].lower()).strip("-")[:40].strip("-")
    space_key = f"{slug or 'model'}-{dimension}-w{_WINDOW_TOKENS}-{fingerprint[:8]}"
    spec = {
        "model": model,
        "revision": None,
        "dimension": dimension,
        "window_tokens": _WINDOW_TOKENS,
        "space_type": _SPACE_TYPE,
        "provider": "opensearch",
        "space_key": space_key,
        "fingerprint": fingerprint,
        "tokenizer_sha256": None,
        "dtype_class": "fp32",
    }
    return space_key, spec


def _setting(bind, key: str) -> str | None:
    row = bind.execute(
        sa.text("SELECT value FROM system_settings WHERE key = :key"), {"key": key}
    ).first()
    return row[0] if row else None


def upgrade() -> None:
    """Apply this revision."""
    op.execute(CREATE_TABLES_SQL)
    bind = op.get_bind()
    has_settings = bind.execute(sa.text("SELECT to_regclass('system_settings')")).scalar()
    space_key, spec = seed_space(
        _setting(bind, "search.embedding_model") if has_settings else None,
        _setting(bind, "search.embedding_dimension") if has_settings else None,
    )
    bind.execute(sa.text(SEED_SPACE_SQL), {"space_key": space_key, "spec": json.dumps(spec)})
    bind.execute(sa.text(SEED_PERSONAL_SQL), {"space_key": space_key})
    op.execute(EXTEND_RUN_SQL)


def downgrade() -> None:
    """Revert this revision."""
    op.execute(DOWNGRADE_SQL)
