"""The data subject request log and the privacy export job table (issues #1132, #796).

Why
---
GDPR Art. 12-22 and the US state privacy laws (CCPA/CPRA) give a person rights the controller must
answer within a deadline and be able to show it answered (Art. 5(2) accountability): access and
export, erasure, rectification, restriction, objection. Until now the software handled erasure only.
This revision adds the two tables the in-app handling needs:

* ``privacy_export``: one row per account, profile or organization-member JSON export job: whose
  data (``user_id``, ``ON DELETE CASCADE``: the job and its archive are that person's data), status
  ``pending|running|ready|failed|expired``, the archive's object key, size and sha256, per-kind
  counts and the expiry. At most one ACTIVE (pending or running) export per person, scope, profile
  and organization (``uq_privacy_export_active``, the ``ON CONFLICT`` target that collapses a
  repeated request onto one job);
* ``data_subject_request``: the request log. Kind, status, channel (``self_service`` or
  ``admin_recorded``), the subject (an account, an operator reference for a person with no account,
  or a speaker profile), who recorded and who handled it, the subject's message, received and due
  dates, an optional extension with its reason, the outcome, and links to the export, the erasure
  ledger entry and the consent record that answered it.

A request log is kept after the account it names is erased: ``subject_user_id`` goes to NULL
(``ON DELETE SET NULL``), and the BEFORE UPDATE trigger ``trg_data_subject_request_pseudonymise``
then blanks ``message`` and ``subject_reference``, so the log shows that a request was received and
answered without keeping the person's words. ``subject_user_uuid`` stays (the erasure-ledger model:
it means nothing until a backup restores the account). When a profile-only request loses its
profile, the trigger writes a fixed reference so ``ck_dsr_subject`` still holds.

Every constraint is created with its new table (nothing existing is altered). The detection arm keys
on ``ck_dsr_extension``, created last. Nothing is written until an export or a request is made.

The downgrade REFUSES while any request is logged (the log is accountability evidence). Set
``OT_ALLOW_DSR_DOWNGRADE=1`` to proceed anyway; it then drops both tables and every export job
(the archives themselves stay in object storage until removed by hand).

Community edition: same behaviour; nothing here is edition-specific.

Revision ID: v499_add_data_subject_request_and_export
Revises: v498_add_voiceprint_consent_record
Create Date: 2026-12-09
"""

import os

from alembic import op

# revision identifiers, used by Alembic.
revision = "v499_add_data_subject_request_and_export"
down_revision = "v498_add_voiceprint_consent_record"
branch_labels = None
depends_on = None

#: Frozen copies of the value sets in ``app.models.privacy_export`` and
#: ``app.models.data_subject_request`` at this revision, spelled out in the CHECKs below; the
#: consistency test asserts all three agree.
EXPORT_SCOPES = ("account", "profile", "org_member")
EXPORT_STATUSES = ("pending", "running", "ready", "failed", "expired")
DSR_KINDS = ("access", "export", "erasure", "rectification", "restriction", "objection")
DSR_STATUSES = ("received", "in_progress", "completed", "rejected", "cancelled")
DSR_CHANNELS = ("self_service", "admin_recorded")
DSR_OUTCOMES = (
    "fulfilled",
    "partially_fulfilled",
    "refused_identity",
    "refused_exemption",
    "withdrawn_by_subject",
    "no_data",
)
#: What the pseudonymise trigger writes when a profile-only request loses its profile.
ERASED_PROFILE_REFERENCE = "erased speaker profile"

#: Module-level so the consistency test replays the real statements.
EXPORT_SQL = """
CREATE TABLE IF NOT EXISTS privacy_export (
  id                    SERIAL CONSTRAINT privacy_export_pkey PRIMARY KEY,
  uuid                  UUID NOT NULL CONSTRAINT privacy_export_uuid_key UNIQUE,
  user_id               INTEGER NOT NULL CONSTRAINT privacy_export_user_id_fkey REFERENCES "user"(id) ON DELETE CASCADE,
  organization_id       INTEGER CONSTRAINT privacy_export_organization_id_fkey REFERENCES organization(id) ON DELETE SET NULL,
  scope                 VARCHAR(16) NOT NULL,
  speaker_profile_id    INTEGER CONSTRAINT privacy_export_speaker_profile_id_fkey REFERENCES speaker_profile(id) ON DELETE SET NULL,
  requested_by_user_id  INTEGER CONSTRAINT privacy_export_requested_by_user_id_fkey REFERENCES "user"(id) ON DELETE SET NULL,
  status                VARCHAR(16) NOT NULL DEFAULT 'pending',
  object_key            VARCHAR(512),
  size_bytes            BIGINT,
  sha256                CHAR(64),
  counts                JSONB NOT NULL DEFAULT '{}'::jsonb,
  error_code            VARCHAR(64),
  created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at            TIMESTAMPTZ,
  finished_at           TIMESTAMPTZ,
  expires_at            TIMESTAMPTZ,
  CONSTRAINT ck_privacy_export_scope CHECK (scope IN ('account', 'profile', 'org_member')),
  CONSTRAINT ck_privacy_export_status CHECK (
    status IN ('pending', 'running', 'ready', 'failed', 'expired')),
  -- Only a profile export names a profile. The service always creates one WITH its profile; the
  -- key goes to NULL when the profile is deleted afterwards (a pending job then fails, a ready
  -- archive expires on its own), which must never block the profile's deletion.
  CONSTRAINT ck_privacy_export_profile CHECK (scope = 'profile' OR speaker_profile_id IS NULL),
  CONSTRAINT ck_privacy_export_counts CHECK (jsonb_typeof(counts) = 'object'),
  CONSTRAINT ck_privacy_export_ready CHECK (
    status <> 'ready'
    OR (object_key IS NOT NULL AND expires_at IS NOT NULL AND sha256 IS NOT NULL)),
  CONSTRAINT ck_privacy_export_sha CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$')
);
-- The owner's export list (keyset on id DESC).
CREATE INDEX IF NOT EXISTS ix_privacy_export_user_id ON privacy_export (user_id, id DESC);
-- The retention sweep: ready archives past expiry.
CREATE INDEX IF NOT EXISTS ix_privacy_export_due
  ON privacy_export (expires_at) WHERE status = 'ready';
-- The retention sweep: jobs a lost worker left pending or running.
CREATE INDEX IF NOT EXISTS ix_privacy_export_stale
  ON privacy_export (created_at) WHERE status IN ('pending', 'running');
-- One active export per person, scope, profile and organization: the ON CONFLICT target.
CREATE UNIQUE INDEX IF NOT EXISTS uq_privacy_export_active
  ON privacy_export (user_id, scope, COALESCE(speaker_profile_id, 0), COALESCE(organization_id, 0))
  WHERE status IN ('pending', 'running');
-- Serve the FKs' ON DELETE SET NULL (profile, organization and requester deletes).
CREATE INDEX IF NOT EXISTS ix_privacy_export_profile
  ON privacy_export (speaker_profile_id) WHERE speaker_profile_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_privacy_export_org
  ON privacy_export (organization_id) WHERE organization_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_privacy_export_requested_by
  ON privacy_export (requested_by_user_id) WHERE requested_by_user_id IS NOT NULL;
"""

DSR_SQL = """
CREATE TABLE IF NOT EXISTS data_subject_request (
  id                    SERIAL CONSTRAINT data_subject_request_pkey PRIMARY KEY,
  uuid                  UUID NOT NULL CONSTRAINT data_subject_request_uuid_key UNIQUE,
  organization_id       INTEGER CONSTRAINT data_subject_request_organization_id_fkey REFERENCES organization(id) ON DELETE SET NULL,
  kind                  VARCHAR(16) NOT NULL,
  status                VARCHAR(16) NOT NULL DEFAULT 'received',
  channel               VARCHAR(16) NOT NULL,
  subject_user_id       INTEGER CONSTRAINT data_subject_request_subject_user_id_fkey REFERENCES "user"(id) ON DELETE SET NULL,
  subject_user_uuid     UUID,
  subject_reference     VARCHAR(200),
  speaker_profile_id    INTEGER CONSTRAINT data_subject_request_speaker_profile_id_fkey REFERENCES speaker_profile(id) ON DELETE SET NULL,
  requested_by_user_id  INTEGER CONSTRAINT data_subject_request_requested_by_user_id_fkey REFERENCES "user"(id) ON DELETE SET NULL,
  handled_by_user_id    INTEGER CONSTRAINT data_subject_request_handled_by_user_id_fkey REFERENCES "user"(id) ON DELETE SET NULL,
  message               TEXT,
  received_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  due_at                TIMESTAMPTZ NOT NULL,
  extended_due_at       TIMESTAMPTZ,
  extension_reason      VARCHAR(500),
  completed_at          TIMESTAMPTZ,
  outcome               VARCHAR(32),
  response_note         VARCHAR(2000),
  privacy_export_id     INTEGER CONSTRAINT data_subject_request_privacy_export_id_fkey REFERENCES privacy_export(id) ON DELETE SET NULL,
  erasure_ledger_id     INTEGER CONSTRAINT data_subject_request_erasure_ledger_id_fkey REFERENCES erasure_ledger(id) ON DELETE SET NULL,
  consent_record_id     INTEGER CONSTRAINT data_subject_request_consent_record_id_fkey REFERENCES voiceprint_consent_record(id) ON DELETE SET NULL,
  retain_until          TIMESTAMPTZ,
  updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT ck_dsr_kind CHECK (
    kind IN ('access', 'export', 'erasure', 'rectification', 'restriction', 'objection')),
  CONSTRAINT ck_dsr_status CHECK (
    status IN ('received', 'in_progress', 'completed', 'rejected', 'cancelled')),
  CONSTRAINT ck_dsr_channel CHECK (channel IN ('self_service', 'admin_recorded')),
  CONSTRAINT ck_dsr_subject CHECK (
    subject_user_uuid IS NOT NULL OR subject_reference IS NOT NULL
    OR speaker_profile_id IS NOT NULL OR status IN ('completed', 'rejected', 'cancelled')),
  CONSTRAINT ck_dsr_subject_user_uuid CHECK (
    subject_user_id IS NULL OR subject_user_uuid IS NOT NULL),
  CONSTRAINT ck_dsr_message_len CHECK (message IS NULL OR char_length(message) <= 2000),
  CONSTRAINT ck_dsr_closed CHECK (
    (status IN ('completed', 'rejected', 'cancelled')) = (completed_at IS NOT NULL)),
  CONSTRAINT ck_dsr_outcome CHECK (
    outcome IS NULL OR outcome IN ('fulfilled', 'partially_fulfilled', 'refused_identity',
                                   'refused_exemption', 'withdrawn_by_subject', 'no_data'))
);
-- The org admin's list, filtered by status, keyset on id DESC.
CREATE INDEX IF NOT EXISTS ix_dsr_org_status_id
  ON data_subject_request (organization_id, status, id DESC);
-- The super_admin's list, filtered by status, keyset on id DESC.
CREATE INDEX IF NOT EXISTS ix_dsr_status_id ON data_subject_request (status, id DESC);
-- The subject's own list (and the user deletion's SET NULL).
CREATE INDEX IF NOT EXISTS ix_dsr_subject_id
  ON data_subject_request (subject_user_id, id DESC) WHERE subject_user_id IS NOT NULL;
-- Overdue open requests.
CREATE INDEX IF NOT EXISTS ix_dsr_open_due
  ON data_subject_request (due_at) WHERE status IN ('received', 'in_progress');
-- The retention sweep.
CREATE INDEX IF NOT EXISTS ix_dsr_retain_until
  ON data_subject_request (retain_until) WHERE retain_until IS NOT NULL;
-- Serve the FKs' ON DELETE SET NULL (profile, actors, linked export/ledger/consent record).
CREATE INDEX IF NOT EXISTS ix_dsr_profile
  ON data_subject_request (speaker_profile_id) WHERE speaker_profile_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dsr_requested_by
  ON data_subject_request (requested_by_user_id) WHERE requested_by_user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dsr_handled_by
  ON data_subject_request (handled_by_user_id) WHERE handled_by_user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dsr_privacy_export
  ON data_subject_request (privacy_export_id) WHERE privacy_export_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dsr_erasure_ledger
  ON data_subject_request (erasure_ledger_id) WHERE erasure_ledger_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_dsr_consent_record
  ON data_subject_request (consent_record_id) WHERE consent_record_id IS NOT NULL;

CREATE OR REPLACE FUNCTION data_subject_request_pseudonymise() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
  IF OLD.subject_user_id IS NOT NULL AND NEW.subject_user_id IS NULL THEN
    -- The subject's account is being deleted: keep that a request was answered, not their words.
    NEW.message := NULL;
    NEW.subject_reference := NULL;
  END IF;
  IF OLD.speaker_profile_id IS NOT NULL AND NEW.speaker_profile_id IS NULL
     AND NEW.subject_user_uuid IS NULL AND NEW.subject_reference IS NULL THEN
    NEW.subject_reference := 'erased speaker profile';
  END IF;
  RETURN NEW;
END $fn$;

DROP TRIGGER IF EXISTS trg_data_subject_request_pseudonymise ON data_subject_request;
CREATE TRIGGER trg_data_subject_request_pseudonymise BEFORE UPDATE ON data_subject_request
  FOR EACH ROW EXECUTE FUNCTION data_subject_request_pseudonymise();

-- Created last: the detection arm keys on it.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_dsr_extension') THEN
    ALTER TABLE data_subject_request ADD CONSTRAINT ck_dsr_extension
      CHECK ((extended_due_at IS NULL) = (extension_reason IS NULL));
  END IF;
END $$;
"""

#: Both blocks in the order ``upgrade()`` runs them (the consistency tests replay the join).
UPGRADE_SQL = "".join((EXPORT_SQL, DSR_SQL))

REFUSAL_QUERY = "SELECT count(*) FROM data_subject_request"

DOWNGRADE_SQL = """
DROP TABLE IF EXISTS data_subject_request;
DROP FUNCTION IF EXISTS data_subject_request_pseudonymise();
DROP TABLE IF EXISTS privacy_export;
"""


def upgrade() -> None:
    """Apply the two idempotent blocks: the export jobs, then the request log."""
    op.execute(EXPORT_SQL)
    op.execute(DSR_SQL)


def downgrade() -> None:
    """Refuse while evidence exists (unless overridden), then apply ``DOWNGRADE_SQL``."""
    bind = op.get_bind()
    has_table = bind.exec_driver_sql(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'data_subject_request'"
    ).first()
    if has_table and os.environ.get("OT_ALLOW_DSR_DOWNGRADE") != "1":
        requests = bind.exec_driver_sql(REFUSAL_QUERY).scalar()
        if requests:
            raise RuntimeError(
                f"{requests} data subject request(s) are logged; downgrading would drop that "
                "accountability record. Set OT_ALLOW_DSR_DOWNGRADE=1 to proceed anyway."
            )
    op.execute(DOWNGRADE_SQL)
