"""Replace stored local-model choices the engine does not serve with the default model (v0.7.0).

Why
---
From v0.7.0 every local transcription runs in the engine, which serves the Whisper family
faster-whisper 1.2.1 names (tiny to large-v3 and their English builds, large-v3-turbo and the
distil-whisper builds) and CrisperWhisper on its own runtime, and Parakeet TDT 0.6B v3 and v2 and
TDT-CTC 110M. Releases before it ran Whisper in a Python worker, so an upgraded install can hold a
choice the engine cannot run: a repository name outside the catalog, as the deployment
default (``system_settings`` ``asr.local_model``), a user's local ASR configuration (``user_asr_settings.model_name`` where
``provider = 'local'``) and the request of a file that has not finished
(``media_file.requested_whisper_model``). Left alone, the default would show one model while the
engine ran another, and a file's request would be refused by the engine at transcription time.

The application reads every such value as the default model already
(``local_asr_catalog.served_model_id``); this revision makes the stored data say the same thing
once, and records what it changed:

* the default, a local configuration or an unfinished file's request naming anything other than
  a served model (or faster-whisper's short name of one, ``large`` or ``turbo``) is set to
  ``large-v3-turbo``; a choice of a served model is kept as it is. Completed, cancelled and quarantined files keep
  their request: it is the history of what was asked for, and nothing replays it.
* ``system_settings`` ``asr.unserved_model_replacement`` holds JSON ``{"revision",
  "default_model", "local_model", "user_asr_settings", "media_file", "recorded_at",
  "notice_dismissed"}``: the replaced default (or null) and, per row id, the value each row held.
  The administrator's model panel shows a notice for the replaced default until it is dismissed
  (``services/local_models/model_replacement``). The record is written on every upgrade, also
  when nothing changed, and is this revision's detection marker.

A re-run finds the record and changes nothing. No DDL, no lock beyond the rows it updates; the
two table updates scan ``user_asr_settings`` and ``media_file`` once.

The downgrade puts every recorded value back where the row still holds the default (a value an
administrator or user changed since is left alone) and deletes the record, so an older release
runs the model it was given.

Community edition: same behaviour; nothing here is edition-specific.

Revision ID: v496_replace_unserved_local_models
Revises: v495_add_llm_connection_is_enabled
Create Date: 2026-12-08
"""

import json
import logging

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "v496_replace_unserved_local_models"
down_revision = "v495_add_llm_connection_is_enabled"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

#: ``system_settings`` key of the record. Mirrors
#: ``app.core.constants.asr.ASR_MODEL_REPLACEMENT_RECORD_KEY`` (pinned equal by the consistency test;
#: a migration does not import application code).
RECORD_KEY = "asr.unserved_model_replacement"

#: The catalog ids the engine serves at this revision (frozen; the consistency test checks they are
#: exactly the ones the application serves).
SERVED_MODEL_IDS = (
    "large-v3-turbo",
    "large-v3",
    "large-v2",
    "large-v1",
    "medium",
    "medium.en",
    "distil-large-v3.5",
    "distil-large-v3",
    "distil-large-v2",
    "distil-medium.en",
    "small",
    "small.en",
    "distil-small.en",
    "base",
    "base.en",
    "tiny",
    "tiny.en",
    "parakeet-tdt-0.6b-v3",
    "parakeet-tdt-0.6b-v2",
    "parakeet-tdt-ctc-110m",
    "nyrahealth/faster_CrisperWhisper",
)
#: Short names of served models, which the application resolves (faster-whisper's ``large`` is
#: large-v3 and ``turbo`` large-v3-turbo; CrisperWhisper's three names are its catalog id); a
#: choice stored under one is kept.
SERVED_ALIASES = (
    "large",
    "turbo",
    "crisperwhisper",
    "faster_crisperwhisper",
    "nyrahealth/CrisperWhisper",
)
DEFAULT_MODEL_ID = "large-v3-turbo"

#: File states whose request a dispatch can still replay (a retry, a recovery, a queued run).
REPLAYABLE_FILE_STATUSES = ("pending", "queued", "downloading", "processing", "error", "orphaned")

RECORD_EXISTS_SQL = "SELECT 1 FROM system_settings WHERE key = :key"

REPLACE_DEFAULT_SQL = """
    UPDATE system_settings AS s
       SET value = :default
      FROM system_settings AS o
     WHERE s.id = o.id
       AND o.key = 'asr.local_model'
       AND btrim(coalesce(o.value, '')) <> ''
       AND o.value <> ALL(:served)
 RETURNING o.value
"""

REPLACE_CONFIGS_SQL = """
    UPDATE user_asr_settings AS u
       SET model_name = :default
      FROM user_asr_settings AS o
     WHERE u.id = o.id
       AND o.provider = 'local'
       AND o.model_name <> ALL(:served)
 RETURNING u.id, o.model_name
"""

REPLACE_FILES_SQL = """
    UPDATE media_file AS f
       SET requested_whisper_model = :default
      FROM media_file AS o
     WHERE f.id = o.id
       AND o.requested_whisper_model IS NOT NULL
       AND o.requested_whisper_model <> ALL(:served)
       AND o.status = ANY(:statuses)
 RETURNING f.id, o.requested_whisper_model
"""

RECORD_SQL = """
    INSERT INTO system_settings (key, value, description)
    VALUES (:key, :value, :description)
    ON CONFLICT (key) DO NOTHING
"""

RECORD_DESCRIPTION = (
    "Stored local-model choices the v0.7.0 upgrade replaced with the default model because the "
    "engine does not serve them, with the value each row held. Written once; read by the model "
    "panel's notice."
)

READ_RECORD_SQL = "SELECT value FROM system_settings WHERE key = :key"

RESTORE_DEFAULT_SQL = """
    UPDATE system_settings SET value = :old
     WHERE key = 'asr.local_model' AND value = :default
"""
RESTORE_CONFIG_SQL = """
    UPDATE user_asr_settings SET model_name = :old WHERE id = :id AND model_name = :default
"""
RESTORE_FILE_SQL = """
    UPDATE media_file SET requested_whisper_model = :old
     WHERE id = :id AND requested_whisper_model = :default
"""
DELETE_RECORD_SQL = "DELETE FROM system_settings WHERE key = :key"


def replace_and_record(conn) -> dict:
    """Replace the unserved choices and write the record; a second run changes nothing.

    Module-level so the consistency test runs exactly what the upgrade runs.

    Returns:
        The record written, or ``{}`` when it already existed.
    """
    if conn.execute(sa.text(RECORD_EXISTS_SQL), {"key": RECORD_KEY}).first() is not None:
        return {}
    params = {
        "default": DEFAULT_MODEL_ID,
        "served": [*SERVED_MODEL_IDS, *SERVED_ALIASES],
        "statuses": list(REPLAYABLE_FILE_STATUSES),
    }
    replaced_default = conn.execute(sa.text(REPLACE_DEFAULT_SQL), params).scalar()
    configs = {str(i): old for i, old in conn.execute(sa.text(REPLACE_CONFIGS_SQL), params)}
    files = {str(i): old for i, old in conn.execute(sa.text(REPLACE_FILES_SQL), params)}
    record = {
        "revision": revision,
        "default_model": DEFAULT_MODEL_ID,
        "local_model": replaced_default,
        "user_asr_settings": configs,
        "media_file": files,
        "recorded_at": str(conn.execute(sa.text("SELECT now()")).scalar()),
        "notice_dismissed": False,
    }
    conn.execute(
        sa.text(RECORD_SQL),
        {"key": RECORD_KEY, "value": json.dumps(record), "description": RECORD_DESCRIPTION},
    )
    logger.info(
        "v496: replaced the default local model %r, %d local ASR configuration(s) and %d "
        "unfinished file request(s) with %s (recorded in system_settings %r)",
        replaced_default,
        len(configs),
        len(files),
        DEFAULT_MODEL_ID,
        RECORD_KEY,
    )
    return record


def restore_from_record(conn) -> None:
    """Put back every recorded value a row still holds as the default, then drop the record."""
    raw = conn.execute(sa.text(READ_RECORD_SQL), {"key": RECORD_KEY}).scalar()
    if not isinstance(raw, str) or not raw:
        return
    record = json.loads(raw)
    default = record.get("default_model") or DEFAULT_MODEL_ID
    if record.get("local_model"):
        conn.execute(
            sa.text(RESTORE_DEFAULT_SQL), {"old": record["local_model"], "default": default}
        )
    for sql, rows in (
        (RESTORE_CONFIG_SQL, record.get("user_asr_settings") or {}),
        (RESTORE_FILE_SQL, record.get("media_file") or {}),
    ):
        for row_id, old in rows.items():
            conn.execute(sa.text(sql), {"id": int(row_id), "old": old, "default": default})
    conn.execute(sa.text(DELETE_RECORD_SQL), {"key": RECORD_KEY})


def upgrade() -> None:
    """Replace the stored choices the engine cannot run, and record them."""
    replace_and_record(op.get_bind())


def downgrade() -> None:
    """Restore the recorded choices that were not changed since, and delete the record."""
    restore_from_record(op.get_bind())
