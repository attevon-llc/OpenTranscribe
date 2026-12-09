"""The consent record's database guard: append-only, pseudonymised on erasure, swept only (#1132).

Runs v498's real SQL in a PRIVATE scratch database (the guard is what is tested, and the shared
suite database must not get rows it can never delete). The scratch connection is an ordinary one,
NOT the migration engine's, so ``opentranscribe.audit_maintenance`` is off and the guard applies.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.db.base import engine as shared_engine
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection
from tests.unit.test_v498_migration_consistency import REVISION
from tests.unit.test_v498_migration_consistency import scratch_parents_sql

_INSERT = text(
    """
    INSERT INTO voiceprint_consent_record (uuid, organization_id, subject_kind, media_file_id,
        speaker_profile_id, subject_uuid, action, purpose, lawful_basis, method, notice_key,
        notice_version, notice_sha256, locale, evidence_reference, recorded_by_user_id)
    VALUES (:uuid, :org, :kind, :file, :profile, :subject, 'grant', 'voiceprint_create',
        'consent', 'written_release_on_file', 'us-biometric-release', '1', :sha, 'en',
        'signed release R-1', :user)
    RETURNING id
    """
)


@contextmanager
def _world() -> Iterator[tuple[Connection, dict[str, int]]]:
    """A scratch database at v498; the CALLER holds the suite DDL lock (in its test body)."""
    module = load_revision_module(REVISION)
    with scratch_connection("ot_vcr_guard") as conn:
        conn.execute(text(scratch_parents_sql()))
        conn.execute(text(module.UPGRADE_SQL))
        ids = {
            name: conn.execute(
                text(f"INSERT INTO {table} DEFAULT VALUES RETURNING id")
            ).scalar_one()
            for name, table in (
                ("user", '"user"'),
                ("org", "organization"),
                ("file", "media_file"),
                ("profile", "speaker_profile"),
            )
        }
        yield conn, ids


def _record(conn: Connection, ids: dict[str, int], *, kind: str = "profile") -> int:
    record_id: int = conn.execute(
        _INSERT,
        {
            "uuid": uuid.uuid4(),
            "org": ids["org"],
            "kind": kind,
            "file": ids["file"] if kind == "file" else None,
            "profile": ids["profile"] if kind == "profile" else None,
            "subject": uuid.uuid4(),
            "sha": "a" * 64,
            "user": ids["user"],
        },
    ).scalar_one()
    return record_id


def _refused(conn: Connection, sql: str, params: dict | None = None) -> str:
    with pytest.raises(DBAPIError) as caught, conn.begin_nested():
        conn.execute(text(sql), params or {})
    return str(getattr(caught.value.orig, "pgcode", ""))


def test_a_record_cannot_be_rewritten_deleted_or_truncated():
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with _world() as (conn, ids):
            rid = _record(conn, ids)
            assert _refused(
                conn, "UPDATE voiceprint_consent_record SET purpose = 'profile_sharing'"
            ) == ("42501")
            assert (
                _refused(
                    conn,
                    "UPDATE voiceprint_consent_record SET media_file_id = :f",
                    {"f": ids["file"]},
                )
                == "42501"
            )
            assert (
                _refused(conn, "DELETE FROM voiceprint_consent_record WHERE id = :i", {"i": rid})
                == "42501"
            )
            # A plain TRUNCATE already fails on speaker_profile's FK (0A000); with CASCADE it
            # reaches the table, and the guard's statement trigger is what refuses it.
            assert _refused(conn, "TRUNCATE voiceprint_consent_record") == "0A000"
            assert _refused(conn, "TRUNCATE voiceprint_consent_record CASCADE") == "42501"
            assert (
                conn.execute(text("SELECT count(*) FROM voiceprint_consent_record")).scalar() == 1
            )


def test_deleting_the_subject_pseudonymises_and_keeps_it_with_no_retention_set():
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with _world() as (conn, ids):
            rid = _record(conn, ids)
            conn.execute(text("DELETE FROM speaker_profile WHERE id = :p"), {"p": ids["profile"]})
            row = conn.execute(
                text(
                    "SELECT speaker_profile_id, subject_erased_at, evidence_reference, locale, "
                    "retain_until, notice_key, subject_uuid FROM voiceprint_consent_record WHERE id = :i"
                ),
                {"i": rid},
            ).one()
            assert row.speaker_profile_id is None
            assert row.subject_erased_at is not None
            assert (row.evidence_reference, row.locale) == (None, None)
            assert row.retain_until is None  # 0 = keep
            assert row.notice_key == "us-biometric-release"  # the evidence stays
            assert row.subject_uuid is not None


def test_a_retention_setting_starts_the_clock_and_a_bad_value_reads_as_keep():
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with _world() as (conn, ids):
            conn.execute(
                text(
                    "INSERT INTO system_settings (key, value) "
                    "VALUES ('privacy.consent_record_retention_days', '1095')"
                )
            )
            rid = _record(conn, ids, kind="file")
            conn.execute(text("DELETE FROM media_file WHERE id = :f"), {"f": ids["file"]})
            days = conn.execute(
                text(
                    "SELECT round(extract(epoch FROM retain_until - subject_erased_at) / 86400) "
                    "FROM voiceprint_consent_record WHERE id = :i"
                ),
                {"i": rid},
            ).scalar()
            assert days == 1095
            conn.execute(
                text("UPDATE system_settings SET value = 'soon' WHERE key = :k"),
                {"k": "privacy.consent_record_retention_days"},
            )
            assert (
                conn.execute(text("SELECT privacy_consent_record_retention_days()")).scalar() == 0
            )


def test_the_recorder_and_organization_keys_only_de_attribute():
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with _world() as (conn, ids):
            rid = _record(conn, ids)
            conn.execute(text('DELETE FROM "user" WHERE id = :u'), {"u": ids["user"]})
            conn.execute(text("DELETE FROM organization WHERE id = :o"), {"o": ids["org"]})
            row = conn.execute(
                text(
                    "SELECT recorded_by_user_id, organization_id, subject_erased_at, evidence_reference "
                    "FROM voiceprint_consent_record WHERE id = :i"
                ),
                {"i": rid},
            ).one()
            assert (row.recorded_by_user_id, row.organization_id) == (None, None)
            assert row.subject_erased_at is None  # the subject (the profile) still exists
            assert row.evidence_reference == "signed release R-1"


def test_only_the_sweep_deletes_and_only_after_retain_until():
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with _world() as (conn, ids):
            rid = _record(conn, ids)
            conn.execute(
                text("UPDATE voiceprint_consent_record SET retain_until = now() + interval '1 day'")
            )
            conn.execute(text("SET LOCAL opentranscribe.consent_retention_sweep = 'on'"))
            assert (
                _refused(conn, "DELETE FROM voiceprint_consent_record WHERE id = :i", {"i": rid})
                == "42501"
            )
            conn.execute(
                text("UPDATE voiceprint_consent_record SET retain_until = now() - interval '1 day'")
            )
            conn.execute(text("DELETE FROM voiceprint_consent_record WHERE id = :i"), {"i": rid})
            assert (
                conn.execute(text("SELECT count(*) FROM voiceprint_consent_record")).scalar() == 0
            )


def test_the_profile_consent_state_check_refuses_an_unknown_state():
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with _world() as (conn, ids):
            assert (
                _refused(
                    conn,
                    "UPDATE speaker_profile SET consent_state = 'maybe' WHERE id = :p",
                    {"p": ids["profile"]},
                )
                == "23514"
            )
            rid = _record(conn, ids)
            conn.execute(
                text(
                    "UPDATE speaker_profile SET consent_state = 'granted', consent_record_id = :r"
                ),
                {"r": rid},
            )
            assert (
                conn.execute(text("SELECT consent_state FROM speaker_profile")).scalar()
                == "granted"
            )
