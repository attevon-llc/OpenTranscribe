"""The voiceprint consent record and the speaker profile's consent state (issue #1132).

Why
---
Until now the only consent the software kept was a per-file state (``media_file.voiceprint_consent``,
v454): no record of who stated it, when, against which notice text, for which purpose or on which
lawful basis, and nothing at all for a speaker profile, which is what identifies a named person across
recordings. A biometric-privacy law (BIPA, CUBI) and GDPR Art. 7(1) and Art. 9 ask the controller to be
able to show the consent. This revision adds the evidence and the profile's state:

* ``voiceprint_consent_record``: one append-only row per grant, decline or withdrawal, for a file
  or a profile: purpose, lawful basis, method, the notice key/version/sha256 shown, locale, an
  optional operator evidence reference (e.g. a signed release number), who recorded it and when;
* ``speaker_profile.consent_state`` (``unspecified`` | ``granted`` | ``withdrawn``, NOT NULL DEFAULT
  ``unspecified``), ``consent_record_id`` (the profile's current record, the "consent reference")
  and ``restricted_at`` (Art. 18 restriction of the profile's biometric processing).

The state columns are what the privacy gate reads (fast, indexed); the record is the evidence.
Nothing reads the new columns to make a decision until the consent switches are turned on, and both
default off, so an upgrade changes no behaviour.

The record is protected in the DATABASE (trigger ``trg_voiceprint_consent_record_guard``, modelled on
v451's legal acceptance guard and v462's identity-history guard), so every deletion path behaves the
same:

* INSERT is allowed;
* UPDATE may only set one of ``media_file_id``, ``speaker_profile_id``, ``recorded_by_user_id`` or
  ``organization_id`` to NULL (the FKs' ``ON DELETE SET NULL``) and set ``retain_until``. When the
  SUBJECT goes (file or profile deleted) the row is pseudonymised: ``subject_erased_at`` = now,
  ``evidence_reference`` and ``locale`` blanked, ``subject_uuid`` kept, and ``retain_until`` = now +
  ``privacy.consent_record_retention_days`` when that setting is positive (0 = keep);
* DELETE only under ``opentranscribe.consent_retention_sweep = 'on'`` (set LOCAL by the retention
  sweep) once ``retain_until`` has passed; TRUNCATE refused; the table owner passes under
  ``opentranscribe.audit_maintenance = 'on'`` (v453 ``audit_maintenance_allowed``). Every refusal is
  SQLSTATE 42501. In a single-role deployment that is an accident guard, not a security boundary.

Safe on a populated table: the three ``speaker_profile`` columns are a catalog-only change (a constant
DEFAULT, PostgreSQL 11+), the FK and the CHECK are added ``NOT VALID`` then validated under a 30 s
``lock_timeout``. ``media_file`` is not touched. The detection arm keys on
``ck_speaker_profile_consent_state``, created last.

The downgrade REFUSES while any consent record exists (the v454 precedent: dropping the evidence and
the profile states would let an older build match profiles whose consent was withdrawn). Set
``OT_ALLOW_CONSENT_DOWNGRADE=1`` to proceed anyway.

Community edition: same behaviour; nothing here is edition-specific.

Revision ID: v498_add_voiceprint_consent_record
Revises: v497_seed_search_chunk_settings
Create Date: 2026-12-09
"""

import os

from alembic import op

# revision identifiers, used by Alembic.
revision = "v498_add_voiceprint_consent_record"
down_revision = "v497_seed_search_chunk_settings"
branch_labels = None
depends_on = None

#: Frozen copies of the value sets in ``app.models.voiceprint_consent_record`` at this revision,
#: spelled out in ``UPGRADE_SQL``'s CHECKs; the consistency test asserts all three agree.
SUBJECT_KINDS = ("file", "profile")
ACTIONS = ("grant", "decline", "withdraw")
PURPOSES = ("voiceprint_create", "cross_recording_identification", "profile_sharing")
LAWFUL_BASES = (
    "consent",
    "explicit_consent",
    "contract",
    "legal_obligation",
    "legitimate_interests",
    "employment",
    "other",
)
METHODS = (
    "uploader_statement",
    "subject_self",
    "written_release_on_file",
    "admin_recorded",
    "retention",
    "erasure",
)
PROFILE_CONSENT_STATES = ("unspecified", "granted", "withdrawn")

#: The session switch the retention sweep sets LOCAL to delete expired rows, and the settings key
#: the retention function reads (both spelled out below; the consistency test asserts them).
SWEEP_SWITCH = "opentranscribe.consent_retention_sweep"
RETENTION_SETTING_KEY = "privacy.consent_record_retention_days"

#: Module-level so the consistency test replays the real statements.
TABLE_SQL = """
CREATE TABLE IF NOT EXISTS voiceprint_consent_record (
  id                  SERIAL CONSTRAINT voiceprint_consent_record_pkey PRIMARY KEY,
  uuid                UUID NOT NULL CONSTRAINT voiceprint_consent_record_uuid_key UNIQUE,
  organization_id     INTEGER CONSTRAINT voiceprint_consent_record_organization_id_fkey REFERENCES organization(id) ON DELETE SET NULL,
  subject_kind        VARCHAR(16) NOT NULL,
  media_file_id       INTEGER CONSTRAINT voiceprint_consent_record_media_file_id_fkey REFERENCES media_file(id) ON DELETE SET NULL,
  speaker_profile_id  INTEGER CONSTRAINT voiceprint_consent_record_speaker_profile_id_fkey REFERENCES speaker_profile(id) ON DELETE SET NULL,
  subject_uuid        UUID NOT NULL,
  action              VARCHAR(16) NOT NULL,
  purpose             VARCHAR(40) NOT NULL,
  lawful_basis        VARCHAR(32) NOT NULL,
  method              VARCHAR(32) NOT NULL,
  notice_key          VARCHAR(128),
  notice_version      VARCHAR(32),
  notice_sha256       CHAR(64),
  locale              VARCHAR(35),
  evidence_reference  VARCHAR(200),
  recorded_by_user_id INTEGER CONSTRAINT voiceprint_consent_record_recorded_by_user_id_fkey REFERENCES "user"(id) ON DELETE SET NULL,
  recorded_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  subject_erased_at   TIMESTAMPTZ,
  retain_until        TIMESTAMPTZ,
  CONSTRAINT ck_vcr_subject_kind CHECK (subject_kind IN ('file', 'profile')),
  CONSTRAINT ck_vcr_action CHECK (action IN ('grant', 'decline', 'withdraw')),
  CONSTRAINT ck_vcr_purpose CHECK (
    purpose IN ('voiceprint_create', 'cross_recording_identification', 'profile_sharing')),
  CONSTRAINT ck_vcr_lawful_basis CHECK (
    lawful_basis IN ('consent', 'explicit_consent', 'contract', 'legal_obligation',
                     'legitimate_interests', 'employment', 'other')),
  CONSTRAINT ck_vcr_method CHECK (
    method IN ('uploader_statement', 'subject_self', 'written_release_on_file', 'admin_recorded',
               'retention', 'erasure')),
  CONSTRAINT ck_vcr_notice CHECK (
    (notice_key IS NULL) = (notice_version IS NULL)
    AND (notice_key IS NULL) = (notice_sha256 IS NULL)
    AND (action = 'withdraw' OR notice_key IS NOT NULL)),
  CONSTRAINT ck_vcr_sha CHECK (notice_sha256 IS NULL OR notice_sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_vcr_evidence_len CHECK (
    evidence_reference IS NULL OR char_length(evidence_reference) <= 200)
);
CREATE INDEX IF NOT EXISTS ix_vcr_profile_recorded
  ON voiceprint_consent_record (speaker_profile_id, id DESC) WHERE speaker_profile_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_vcr_file_recorded
  ON voiceprint_consent_record (media_file_id, id DESC) WHERE media_file_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_vcr_org_id
  ON voiceprint_consent_record (organization_id, id DESC);
CREATE INDEX IF NOT EXISTS ix_vcr_retain_until
  ON voiceprint_consent_record (retain_until) WHERE retain_until IS NOT NULL;
-- Serves the user deletion's ON DELETE SET NULL of the recorder.
CREATE INDEX IF NOT EXISTS ix_vcr_recorded_by
  ON voiceprint_consent_record (recorded_by_user_id) WHERE recorded_by_user_id IS NOT NULL;
"""

GUARD_SQL = """
CREATE OR REPLACE FUNCTION privacy_consent_record_retention_days() RETURNS integer
LANGUAGE plpgsql STABLE AS $fn$
DECLARE raw text;
BEGIN
  SELECT value INTO raw FROM system_settings
   WHERE key = 'privacy.consent_record_retention_days';
  IF raw IS NOT NULL AND btrim(raw) ~ '^[0-9]{1,6}$' THEN
    RETURN btrim(raw)::integer;
  END IF;
  RETURN 0;
EXCEPTION WHEN OTHERS THEN
  -- A settings read must never make a file, profile or user deletion fail: 0 = keep.
  RETURN 0;
END $fn$;

CREATE OR REPLACE FUNCTION voiceprint_consent_record_guard() RETURNS trigger
LANGUAGE plpgsql AS $fn$
DECLARE
  days integer;
  fks text[] := ARRAY['media_file_id', 'speaker_profile_id', 'recorded_by_user_id',
                      'organization_id', 'retain_until'];
BEGIN
  IF audit_maintenance_allowed(TG_RELID) THEN
    IF TG_LEVEL = 'STATEMENT' THEN RETURN NULL; END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'voiceprint consent records are evidence: TRUNCATE refused'
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF coalesce(current_setting('opentranscribe.consent_retention_sweep', true), '') = 'on'
       AND OLD.retain_until IS NOT NULL AND OLD.retain_until < now() THEN
      RETURN OLD;
    END IF;
    RAISE EXCEPTION 'voiceprint consent records are evidence: only the retention sweep may '
      'delete one, after retain_until' USING ERRCODE = 'insufficient_privilege';
  END IF;

  -- UPDATE: only the four keys going to NULL (their FKs' SET NULL) and retain_until.
  IF (to_jsonb(NEW) - fks) IS DISTINCT FROM (to_jsonb(OLD) - fks)
     OR (NEW.media_file_id IS NOT NULL AND NEW.media_file_id IS DISTINCT FROM OLD.media_file_id)
     OR (NEW.speaker_profile_id IS NOT NULL
         AND NEW.speaker_profile_id IS DISTINCT FROM OLD.speaker_profile_id)
     OR (NEW.recorded_by_user_id IS NOT NULL
         AND NEW.recorded_by_user_id IS DISTINCT FROM OLD.recorded_by_user_id)
     OR (NEW.organization_id IS NOT NULL
         AND NEW.organization_id IS DISTINCT FROM OLD.organization_id) THEN
    RAISE EXCEPTION 'voiceprint consent records are append-only: UPDATE refused'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF OLD.subject_erased_at IS NULL
     AND ((OLD.media_file_id IS NOT NULL AND NEW.media_file_id IS NULL)
          OR (OLD.speaker_profile_id IS NOT NULL AND NEW.speaker_profile_id IS NULL)) THEN
    -- The file or profile is being deleted: pseudonymise, and start the clock when one is set.
    NEW.subject_erased_at := now();
    NEW.evidence_reference := NULL;
    NEW.locale := NULL;
    days := privacy_consent_record_retention_days();
    IF days > 0 THEN
      NEW.retain_until := now() + make_interval(days => days);
    END IF;
  END IF;
  RETURN NEW;
END $fn$;

DROP TRIGGER IF EXISTS trg_audit_guard_truncate_voiceprint_consent_record
  ON voiceprint_consent_record;
CREATE TRIGGER trg_audit_guard_truncate_voiceprint_consent_record BEFORE TRUNCATE
  ON voiceprint_consent_record
  FOR EACH STATEMENT EXECUTE FUNCTION voiceprint_consent_record_guard();
DROP TRIGGER IF EXISTS trg_voiceprint_consent_record_guard ON voiceprint_consent_record;
CREATE TRIGGER trg_voiceprint_consent_record_guard BEFORE UPDATE OR DELETE
  ON voiceprint_consent_record
  FOR EACH ROW EXECUTE FUNCTION voiceprint_consent_record_guard();
"""

PROFILE_SQL = """
SET LOCAL lock_timeout = '30s';
ALTER TABLE speaker_profile ADD COLUMN IF NOT EXISTS consent_state VARCHAR(16) NOT NULL
  DEFAULT 'unspecified';
ALTER TABLE speaker_profile ADD COLUMN IF NOT EXISTS consent_record_id INTEGER;
ALTER TABLE speaker_profile ADD COLUMN IF NOT EXISTS restricted_at TIMESTAMPTZ;
-- Serves the record's retention delete (FK SET NULL) and the admin consent list by state.
CREATE INDEX IF NOT EXISTS ix_speaker_profile_consent_record_id
  ON speaker_profile (consent_record_id) WHERE consent_record_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_speaker_profile_consent_state_id
  ON speaker_profile (consent_state, id DESC);
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_speaker_profile_consent_record')
  THEN
    ALTER TABLE speaker_profile ADD CONSTRAINT fk_speaker_profile_consent_record
      FOREIGN KEY (consent_record_id) REFERENCES voiceprint_consent_record(id)
      ON DELETE SET NULL NOT VALID;
  END IF;
END $$;
ALTER TABLE speaker_profile VALIDATE CONSTRAINT fk_speaker_profile_consent_record;
-- Created last: the detection arm keys on it.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_speaker_profile_consent_state')
  THEN
    ALTER TABLE speaker_profile ADD CONSTRAINT ck_speaker_profile_consent_state
      CHECK (consent_state IN ('unspecified', 'granted', 'withdrawn')) NOT VALID;
  END IF;
END $$;
ALTER TABLE speaker_profile VALIDATE CONSTRAINT ck_speaker_profile_consent_state;
"""

#: The three blocks in the order ``upgrade()`` runs them (the consistency tests replay the join).
UPGRADE_STEPS = (TABLE_SQL, GUARD_SQL, PROFILE_SQL)
UPGRADE_SQL = "".join(UPGRADE_STEPS)

REFUSAL_QUERY = "SELECT count(*) FROM voiceprint_consent_record"

DOWNGRADE_SQL = """
ALTER TABLE speaker_profile DROP CONSTRAINT IF EXISTS ck_speaker_profile_consent_state;
ALTER TABLE speaker_profile DROP CONSTRAINT IF EXISTS fk_speaker_profile_consent_record;
DROP INDEX IF EXISTS ix_speaker_profile_consent_state_id;
DROP INDEX IF EXISTS ix_speaker_profile_consent_record_id;
ALTER TABLE speaker_profile DROP COLUMN IF EXISTS restricted_at;
ALTER TABLE speaker_profile DROP COLUMN IF EXISTS consent_record_id;
ALTER TABLE speaker_profile DROP COLUMN IF EXISTS consent_state;
DROP TABLE IF EXISTS voiceprint_consent_record;
DROP FUNCTION IF EXISTS voiceprint_consent_record_guard();
DROP FUNCTION IF EXISTS privacy_consent_record_retention_days();
"""


def upgrade() -> None:
    """Apply the three idempotent blocks: the table, its guard, the profile columns."""
    op.execute(TABLE_SQL)
    op.execute(GUARD_SQL)
    op.execute(PROFILE_SQL)


def downgrade() -> None:
    """Refuse while evidence exists (unless overridden), then apply ``DOWNGRADE_SQL``."""
    bind = op.get_bind()
    has_table = bind.exec_driver_sql(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'voiceprint_consent_record'"
    ).first()
    if has_table and os.environ.get("OT_ALLOW_CONSENT_DOWNGRADE") != "1":
        records = bind.exec_driver_sql(REFUSAL_QUERY).scalar()
        if records:
            raise RuntimeError(
                f"{records} voiceprint consent record(s) exist; downgrading would drop that "
                "evidence and every speaker profile's consent state, and an older build would "
                "match profiles whose consent was withdrawn. Set OT_ALLOW_CONSENT_DOWNGRADE=1 "
                "to proceed anyway."
            )
    op.execute(DOWNGRADE_SQL)
