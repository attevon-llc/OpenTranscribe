"""Unit tests for the scheduled-backup service (Feature C).

Covers: settings round-trip (DB-backed, savepoint-rolled-back), cron parsing + due-check
with frozen times, GFS retention pruning over fake dump files, and the destination-missing
no-op path. The ``pg_dump``/``gpg`` subprocess boundary is mocked — no real DB dump runs.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC
from datetime import datetime
from pathlib import Path
from unittest import mock

import pytest

import app.core.constants.backup as backup_constants
from app.services.backup import backup_config
from app.services.backup import backup_cron
from app.services.backup import backup_retention
from app.services.backup import backup_s3
from app.services.backup import backup_service as bs
from app.services.system import system_settings_service as sss
from tests.fixtures.fake_s3 import FakeS3Client

# This file, test_backup_metrics.py, and test_backup_alerts.py all upsert the same
# backup.* SystemSettings keys (bs.KEY_*) with no coordination between them — under
# `-n auto` two workers inserting overlapping keys in different orders can deadlock on
# the system_settings_key_key unique index (issue #389). Same pattern/precedent as
# test_media_mirror_service.py's "media_mirror_system_settings" group.
pytestmark = pytest.mark.xdist_group("backup_system_settings")


# =============================================================================
# Settings round-trip (DB-backed)
# =============================================================================
def test_get_settings_returns_coded_defaults(db_session):
    # Precondition: no backup.* rows persisted. The dev stack may carry admin
    # overrides from earlier manual testing, so clear them within this savepoint
    # (rolled back at teardown) to assert the unset/coded-default behavior
    # deterministically — never depends on ambient DB state.
    from app.models.system_settings import SystemSettings

    db_session.query(SystemSettings).filter(SystemSettings.key.like("backup.%")).delete(
        synchronize_session=False
    )

    cfg = backup_config.get_settings(db_session)
    assert cfg["enabled"] is backup_constants.DEFAULT_BACKUP_ENABLED
    assert cfg["schedule"] == backup_constants.DEFAULT_BACKUP_SCHEDULE
    assert cfg["destination"] == backup_constants.DEFAULT_BACKUP_DESTINATION
    assert cfg["retention_daily"] == backup_constants.DEFAULT_BACKUP_RETENTION_DAILY
    assert cfg["retention_weekly"] == backup_constants.DEFAULT_BACKUP_RETENTION_WEEKLY
    assert cfg["retention_monthly"] == backup_constants.DEFAULT_BACKUP_RETENTION_MONTHLY
    assert cfg["encrypt"] is backup_constants.DEFAULT_BACKUP_ENCRYPT
    assert cfg["include_opensearch"] is backup_constants.DEFAULT_BACKUP_INCLUDE_OPENSEARCH
    assert cfg["last_run_at"] is None
    assert cfg["last_result"] is None


def test_update_settings_roundtrip(db_session):
    out = backup_config.update_settings(
        db_session,
        enabled=True,
        schedule="30 2 * * *",
        destination="/mnt/backups",
        retention_daily=3,
        retention_weekly=2,
        retention_monthly=1,
        encrypt=True,
        passphrase_file="/backups/.pass",
        include_opensearch=True,
    )
    assert out["enabled"] is True
    assert out["schedule"] == "30 2 * * *"
    assert out["destination"] == "/mnt/backups"
    assert out["retention_daily"] == 3
    assert out["encrypt"] is True
    assert out["passphrase_file"] == "/backups/.pass"
    # Re-read from DB (fresh fetch) confirms persistence.
    assert backup_config.get_settings(db_session)["schedule"] == "30 2 * * *"


def test_update_settings_rejects_bad_cron(db_session):
    with pytest.raises(ValueError, match="Invalid cron"):
        backup_config.update_settings(db_session, schedule="not a cron")


def test_partial_update_leaves_other_fields(db_session):
    backup_config.update_settings(db_session, enabled=True, retention_daily=9)
    backup_config.update_settings(db_session, retention_daily=4)
    cfg = backup_config.get_settings(db_session)
    assert cfg["enabled"] is True  # untouched
    assert cfg["retention_daily"] == 4


# =============================================================================
# Cron parsing
# =============================================================================
@pytest.mark.parametrize(
    "expr",
    ["0 3 * * *", "*/5 * * * *", "30 2 * * 1", "0 0 1 * *", "15 1,13 * * *", "0 9-17 * * 1-5"],
)
def test_valid_cron(expr):
    assert backup_cron.is_valid_cron(expr)


@pytest.mark.parametrize(
    "expr",
    ["", "0 3 * *", "60 3 * * *", "0 24 * * *", "0 3 * * 9", "a b c d e", "0 3 * * */0"],
)
def test_invalid_cron(expr):
    assert not backup_cron.is_valid_cron(expr)


# =============================================================================
# Due-check (frozen times)
# =============================================================================
def _utc(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=UTC)


def test_first_run_fires_on_exact_cron_minute_and_shortly_after():
    assert backup_cron.is_due("0 3 * * *", None, _utc(2026, 6, 7, 3, 0)) is True
    # The beat does not tick on the cron minute; the next tick must still catch it.
    assert backup_cron.is_due("0 3 * * *", None, _utc(2026, 6, 7, 3, 1)) is True


def test_never_run_default_schedules_become_due_on_off_minute_ticks():
    # Shipped defaults: mirror 30 3 (beat ticks 2-59/5), directory sync 0 4 (ticks 7,22,37,52).
    assert backup_cron.is_due("30 3 * * *", None, _utc(2026, 6, 7, 3, 32)) is True
    assert backup_cron.is_due("0 4 * * *", None, _utc(2026, 6, 7, 4, 7)) is True


def test_never_run_not_due_before_or_long_after_cron_minute():
    assert backup_cron.is_due("30 3 * * *", None, _utc(2026, 6, 7, 3, 27)) is False
    # Enabling at 10:00 must not fire the stale 03:00 occurrence.
    assert backup_cron.is_due("0 3 * * *", None, _utc(2026, 6, 7, 10, 0)) is False


def test_never_run_does_not_double_fire_once_stamped():
    # The task stamps last_run_at at dispatch; the following ticks must not re-fire.
    stamp = _utc(2026, 6, 7, 3, 32).isoformat()
    assert backup_cron.is_due("30 3 * * *", stamp, _utc(2026, 6, 7, 3, 37)) is False
    assert backup_cron.is_due("30 3 * * *", stamp, _utc(2026, 6, 7, 3, 42)) is False


def test_due_when_matching_minute_in_gap():
    # Beat last fired at 02:55; now 03:05 → the 03:00 cron minute is in the window.
    last = _utc(2026, 6, 7, 2, 55).isoformat()
    assert backup_cron.is_due("0 3 * * *", last, _utc(2026, 6, 7, 3, 5)) is True


def test_not_due_when_no_match_in_gap():
    last = _utc(2026, 6, 7, 3, 5).isoformat()
    assert backup_cron.is_due("0 3 * * *", last, _utc(2026, 6, 7, 3, 50)) is False


def test_not_due_when_last_run_after_now():
    last = _utc(2026, 6, 7, 4, 0).isoformat()
    assert backup_cron.is_due("0 3 * * *", last, _utc(2026, 6, 7, 3, 30)) is False


def test_does_not_refire_same_window():
    # Already ran at exactly 03:00; a tick at 03:02 must not re-fire.
    last = _utc(2026, 6, 7, 3, 0).isoformat()
    assert backup_cron.is_due("0 3 * * *", last, _utc(2026, 6, 7, 3, 2)) is False


def test_stale_last_run_still_fires_once():
    # Weeks of downtime; should still detect a due minute (capped scan).
    last = _utc(2026, 5, 1, 3, 0).isoformat()
    assert backup_cron.is_due("0 3 * * *", last, _utc(2026, 6, 7, 3, 0)) is True


def test_weekly_cron_day_of_week():
    # "30 2 * * 1" = Mondays 02:30. 2026-06-08 is a Monday.
    assert backup_cron.is_due("30 2 * * 1", None, _utc(2026, 6, 8, 2, 30)) is True
    assert backup_cron.is_due("30 2 * * 1", None, _utc(2026, 6, 9, 2, 30)) is False  # Tuesday


# =============================================================================
# GFS retention pruning
# =============================================================================
def _name(dt: datetime, gpg: bool = False) -> str:
    suffix = ".dump.gpg" if gpg else ".dump"
    return f"opentranscribe-{dt:%Y%m%d-%H%M%S}{suffix}"


def test_select_keeps_recent_dailies():
    names = [_name(_utc(2026, 6, d, 3, 0)) for d in range(1, 11)]  # 10 consecutive days
    to_delete = backup_retention.select_backups_to_delete(
        names, retention_daily=7, retention_weekly=0, retention_monthly=0
    )
    # Keeps the 7 newest (June 4-10), deletes the 3 oldest (June 1-3).
    assert len(to_delete) == 3
    assert _name(_utc(2026, 6, 1, 3, 0)) in to_delete
    assert _name(_utc(2026, 6, 10, 3, 0)) not in to_delete


def test_select_ignores_unknown_files():
    names = ["random.txt", "notes.md", _name(_utc(2026, 6, 1, 3, 0))]
    to_delete = backup_retention.select_backups_to_delete(
        names, retention_daily=0, retention_weekly=0, retention_monthly=0
    )
    assert "random.txt" not in to_delete
    assert "notes.md" not in to_delete


def test_gfs_tiers_combine():
    # Daily backups for 90 days; daily=7, weekly=4, monthly=3 should keep a spread.
    base = _utc(2026, 6, 30, 3, 0)
    names = [
        _name(base.replace(day=1) - __import__("datetime").timedelta(days=i)) for i in range(90)
    ]
    to_delete = backup_retention.select_backups_to_delete(
        names, retention_daily=7, retention_weekly=4, retention_monthly=3
    )
    kept = set(names) - set(to_delete)
    # At least daily(7) + some weekly/monthly survive; far fewer than 90.
    assert 7 <= len(kept) <= 20
    assert len(to_delete) == 90 - len(kept)


def test_prune_backups_deletes_on_disk(tmp_path):
    for d in range(1, 11):
        (tmp_path / _name(_utc(2026, 6, d, 3, 0))).write_text("dump")
    cfg = {"retention_daily": 7, "retention_weekly": 0, "retention_monthly": 0}
    deleted = backup_retention.prune_backups(str(tmp_path), cfg)
    assert len(deleted) == 3
    remaining = {p.name for p in tmp_path.iterdir()}
    assert len(remaining) == 7


def test_prune_backups_no_dir_returns_empty():
    assert (
        backup_retention.prune_backups(
            "/nonexistent/path/zzz",
            {"retention_daily": 7, "retention_weekly": 0, "retention_monthly": 0},
        )
        == []
    )


# =============================================================================
# Destination status + listing
# =============================================================================
def test_destination_status_missing():
    st = backup_config.destination_status("/nonexistent/zzz")
    assert st["exists"] is False
    assert st["writable"] is False
    assert st["mounted"] is False


def test_destination_status_writable(tmp_path):
    st = backup_config.destination_status(str(tmp_path))
    assert st["exists"] is True
    assert st["writable"] is True


def test_list_backups_newest_first(tmp_path):
    (tmp_path / _name(_utc(2026, 6, 1, 3, 0))).write_text("a")
    (tmp_path / _name(_utc(2026, 6, 3, 3, 0), gpg=True)).write_text("b")
    (tmp_path / "ignore.txt").write_text("x")
    out = backup_retention.list_backups(str(tmp_path))
    assert [b["filename"] for b in out] == [
        _name(_utc(2026, 6, 3, 3, 0), gpg=True),
        _name(_utc(2026, 6, 1, 3, 0)),
    ]
    assert out[0]["encrypted"] is True
    assert out[1]["encrypted"] is False


# =============================================================================
# perform_backup — no-op + mocked pg_dump
# =============================================================================
def test_perform_backup_noop_when_destination_missing(db_session):
    backup_config.update_settings(db_session, destination="/nonexistent/backups/zzz")
    result = bs.perform_backup(db_session)
    assert result["ok"] is False
    assert result["status"] == "no_destination"
    # last_result recorded for the UI.
    cfg = backup_config.get_settings(db_session)
    assert cfg["last_result"]["status"] == "no_destination"
    assert cfg["last_run_at"] is not None


def test_perform_backup_success_mocked(db_session, tmp_path):
    backup_config.update_settings(db_session, destination=str(tmp_path), encrypt=False)

    def fake_run(cmd, **kwargs):
        # Emulate pg_dump writing to its stdout target.
        out = kwargs.get("stdout")
        if out is not None:
            out.write(b"FAKE PGDUMP DATA")
            out.flush()
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with mock.patch("app.services.backup.backup_service.subprocess.run", side_effect=fake_run) as m:
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert result["status"] == "success"
    assert result["filename"].startswith("opentranscribe-")
    assert result["filename"].endswith(".dump")
    assert result["size_bytes"] > 0
    # pg_dump invoked with custom format + a --dbname URL, no shell.
    called_cmd = m.call_args.args[0]
    assert called_cmd[0] == "pg_dump"
    assert "--format=custom" in called_cmd
    # The artifact actually exists on disk.
    assert (tmp_path / result["filename"]).is_file()


def test_perform_backup_records_error_on_pgdump_failure(db_session, tmp_path, caplog):
    """pg_dump's stderr is diagnosable in the LOG, never in the admin-facing result.

    ``result["error"]`` is rendered on GET /admin/backup and /admin/backup/status, and
    pg_dump's stderr can carry PGHOST/PGUSER/the database name (#914). Only the command
    name and exit code survive into the response; the raw stderr must still reach the log
    or the now-opaque failure would be undiagnosable.
    """
    backup_config.update_settings(db_session, destination=str(tmp_path))

    def boom(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd, stderr=b"connection refused")

    with (
        mock.patch("app.services.backup.backup_service.subprocess.run", side_effect=boom),
        caplog.at_level("ERROR", logger="app.services.backup.backup_service"),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is False
    assert result["status"] == "error"
    assert result["error"] == "pg_dump failed (exit 1)"
    assert "connection refused" not in result["error"]
    # ...but the operator can still diagnose it from the log.
    assert "connection refused" in caplog.text
    # No partial dump left behind.
    assert list(Path(tmp_path).glob("*.dump")) == []


def test_perform_backup_encrypt_requires_passphrase(db_session, tmp_path):
    backup_config.update_settings(
        db_session, destination=str(tmp_path), encrypt=True, passphrase_file=""
    )

    def fake_run(cmd, **kwargs):
        out = kwargs.get("stdout")
        if out is not None:
            out.write(b"DATA")
            out.flush()
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with mock.patch("app.services.backup.backup_service.subprocess.run", side_effect=fake_run):
        result = bs.perform_backup(db_session)

    # Encryption requested but no passphrase file → error, not a silent plaintext dump.
    assert result["ok"] is False
    assert result["status"] == "error"


def test_last_result_json_roundtrips(db_session):
    backup_config.update_settings(db_session, destination="/nonexistent/zzz")
    bs.perform_backup(db_session)
    from app.services.system import system_settings_service as sss

    raw = sss.get_setting(db_session, backup_config.KEY_LAST_RESULT)
    assert raw is not None  # perform_backup always records a result
    assert json.loads(raw)["status"] == "no_destination"


# =============================================================================
# S3 destination — settings, secret contract, retention, upload path
# =============================================================================
def test_s3_settings_defaults(db_session):
    cfg = backup_config.get_settings(db_session)
    assert cfg["destination_type"] == backup_constants.DEFAULT_BACKUP_DESTINATION_TYPE == "local"
    assert cfg["s3_bucket"] == ""
    assert cfg["s3_prefix"] == backup_constants.DEFAULT_BACKUP_S3_PREFIX == "opentranscribe/"
    assert cfg["s3_secret_key_set"] is False


def test_destination_type_validation(db_session):
    with pytest.raises(ValueError, match="destination_type"):
        backup_config.update_settings(db_session, destination_type="ftp")


def test_destination_type_switching(db_session):
    backup_config.update_settings(db_session, destination_type="s3", s3_bucket="mybucket")
    cfg = backup_config.get_settings(db_session)
    assert cfg["destination_type"] == "s3"
    assert cfg["s3_bucket"] == "mybucket"
    backup_config.update_settings(db_session, destination_type="local")
    assert backup_config.get_settings(db_session)["destination_type"] == "local"


def test_s3_secret_is_encrypted_and_never_echoed(db_session):
    backup_config.update_settings(db_session, s3_secret_key="super-secret-value")
    cfg = backup_config.get_settings(db_session)
    # The settings dict NEVER contains the secret — only a bool flag.
    assert "s3_secret_key" not in cfg
    assert cfg["s3_secret_key_set"] is True
    # Stored value is encrypted at rest (not the plaintext).
    raw = sss.get_setting(db_session, backup_config.KEY_S3_SECRET_KEY)
    assert raw is not None
    assert raw != "super-secret-value"
    # But the service can decrypt it back for runtime use.
    assert backup_config.get_s3_secret_key(db_session) == "super-secret-value"


def test_s3_secret_blank_leaves_unset_then_can_clear(db_session):
    # Setting a secret then clearing it with an empty string removes it.
    backup_config.update_settings(db_session, s3_secret_key="abc123")
    assert backup_config.get_settings(db_session)["s3_secret_key_set"] is True
    backup_config.update_settings(db_session, s3_secret_key="")
    assert backup_config.get_settings(db_session)["s3_secret_key_set"] is False


def test_select_to_delete_works_on_s3_keys():
    # The retention selector is backend-agnostic — feed it full object keys.
    prefix = "opentranscribe/"
    keys = [f"{prefix}{_name(_utc(2026, 6, d, 3, 0))}" for d in range(1, 11)]
    to_delete = backup_retention.select_backups_to_delete(
        keys, retention_daily=7, retention_weekly=0, retention_monthly=0
    )
    assert len(to_delete) == 3
    assert f"{prefix}{_name(_utc(2026, 6, 1, 3, 0))}" in to_delete
    assert f"{prefix}{_name(_utc(2026, 6, 10, 3, 0))}" not in to_delete


# _FakeS3Client used to be defined here. It now has a second consumer
# (tests/unit/backup/test_backup_fetch.py, issue #600) and lives in tests/fixtures/fake_s3.py so the
# two cannot drift; kept importable under the old private name for this file's existing uses.
_FakeS3Client = FakeS3Client


def _pgdump_writes(payload=b"FAKE PGDUMP DATA"):
    def fake_run(cmd, **kwargs):
        out = kwargs.get("stdout")
        if out is not None:
            out.write(payload)
            out.flush()
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    return fake_run


def test_s3_backup_success_uploads_and_cleans_temp(db_session, tmp_path):
    backup_config.update_settings(
        db_session,
        destination_type="s3",
        destination=str(tmp_path),  # scratch dir for the temp dump
        s3_bucket="backups",
        s3_prefix="ot/",
        encrypt=False,
    )
    fake = _FakeS3Client()

    with (
        mock.patch(
            "app.services.backup.backup_service.subprocess.run", side_effect=_pgdump_writes()
        ),
        mock.patch("app.services.backup.backup_service._build_s3_client", return_value=fake),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert result["status"] == "success"
    assert result["path"].startswith("s3://backups/ot/")
    # The dump landed in the bucket under the prefix, plus the recovery README (#243).
    assert len(fake.uploaded) == 2
    bucket, key = fake.uploaded[0]
    assert bucket == "backups"
    assert key.startswith("ot/opentranscribe-")
    assert key.endswith(".dump")
    assert fake.uploaded[1] == ("backups", "ot/RECOVERY-README.txt")
    assert result["recovery"]["status"] == "readme_written"
    # No temp dump (or recovery artifact) left behind in the scratch dir.
    assert list(Path(tmp_path).glob("*.dump")) == []
    assert not (tmp_path / "RECOVERY-README.txt").exists()


def test_s3_backup_prunes_bucket(db_session, tmp_path):
    backup_config.update_settings(
        db_session,
        destination_type="s3",
        destination=str(tmp_path),
        s3_bucket="backups",
        s3_prefix="ot/",
        retention_daily=2,
        retention_weekly=0,
        retention_monthly=0,
    )
    # Seed 5 older daily backups already in the bucket.
    existing = {f"ot/{_name(_utc(2026, 6, d, 3, 0))}": 100 for d in range(1, 6)}
    fake = _FakeS3Client(objects=existing)

    with (
        mock.patch(
            "app.services.backup.backup_service.subprocess.run", side_effect=_pgdump_writes()
        ),
        mock.patch("app.services.backup.backup_service._build_s3_client", return_value=fake),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    # daily=2 → only the 2 newest survive across (5 seeded + 1 new) = 6; 4 pruned.
    assert len(result["pruned"]) == 4
    assert len(fake.deleted) == 4


def test_s3_backup_no_bucket_is_graceful(db_session):
    backup_config.update_settings(db_session, destination_type="s3", s3_bucket="")
    result = bs.perform_backup(db_session)
    assert result["ok"] is False
    assert result["status"] == "no_destination"


def test_s3_backup_upload_failure_recorded_not_raised(db_session, tmp_path, caplog):
    """An upload failure is recorded as the CLASS of failure, with the cause in the log.

    A boto3 ClientError can quote the endpoint_url/bucket/region, and ``result["error"]``
    is admin-facing (#914) — so only the exception class survives into the response.
    """
    backup_config.update_settings(
        db_session,
        destination_type="s3",
        destination=str(tmp_path),
        s3_bucket="backups",
    )

    class _Boom(_FakeS3Client):
        def upload_file(self, *a, **k):
            raise RuntimeError("network unreachable")

    with (
        mock.patch(
            "app.services.backup.backup_service.subprocess.run", side_effect=_pgdump_writes()
        ),
        mock.patch("app.services.backup.backup_service._build_s3_client", return_value=_Boom()),
        caplog.at_level("ERROR", logger="app.services.backup.backup_service"),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is False
    assert result["status"] == "error"
    assert result["error"] == "S3 backup failed (RuntimeError)"
    assert "network unreachable" not in result["error"]
    # The traceback logged alongside it still names the real cause.
    assert "network unreachable" in caplog.text
    # Temp dump cleaned up despite the failure.
    assert list(Path(tmp_path).glob("*.dump")) == []


def test_s3_bucket_status_graceful_on_failure(db_session):
    cfg = backup_config.get_settings(db_session)
    cfg["s3_bucket"] = "backups"
    with mock.patch(
        "app.services.backup.backup_s3._build_s3_client",
        return_value=_FakeS3Client(bucket_ok=False),
    ):
        status = backup_s3.s3_bucket_status(cfg, db_session)
    assert status["reachable"] is False
    assert status["error"] is not None


def test_s3_connection_test_uses_override_secret(db_session):
    cfg = backup_config.get_settings(db_session)
    cfg["s3_bucket"] = "backups"
    fake = _FakeS3Client()
    with mock.patch("app.services.backup.backup_s3._build_s3_client", return_value=fake) as m:
        result = backup_s3.test_s3_connection(cfg, db_session, override_secret="typed-secret")
    assert result["ok"] is True
    # The override secret was passed straight to the client builder (not the stored one).
    assert m.call_args.args[1] == "typed-secret"


def test_list_backups_s3_parses_and_sorts(db_session):
    cfg = backup_config.get_settings(db_session)
    cfg["s3_bucket"] = "backups"
    cfg["s3_prefix"] = "ot/"
    objects = {
        "ot/opentranscribe-20260601-030000.dump": 10,
        "ot/opentranscribe-20260603-030000.dump.gpg": 20,
        "ot/not-a-backup.txt": 5,
    }
    with mock.patch(
        "app.services.backup.backup_s3._build_s3_client",
        return_value=_FakeS3Client(objects=objects),
    ):
        listed = backup_s3.list_backups_s3(cfg, db_session)
    # Unknown file ignored; newest first; prefix stripped from filename.
    assert len(listed) == 2
    assert listed[0]["filename"] == "opentranscribe-20260603-030000.dump.gpg"
    assert listed[0]["encrypted"] is True
    assert listed[1]["filename"] == "opentranscribe-20260601-030000.dump"


# =============================================================================
# Prune-failure isolation (#244): a failed prune warns but never fails the run
# =============================================================================
def test_prune_failure_does_not_fail_local_backup(db_session, tmp_path, caplog):
    """The dump still succeeds; the prune warning names the failure class, not its text.

    ``prune_error`` is rendered on GET /admin/backup and /admin/backup/status, so an
    OSError's strerror (which carries a filesystem path) never reaches it (#914).
    """
    backup_config.update_settings(db_session, destination=str(tmp_path), encrypt=False)

    with (
        mock.patch(
            "app.services.backup.backup_service.subprocess.run", side_effect=_pgdump_writes()
        ),
        mock.patch(
            "app.services.backup.backup_service.prune_backups", side_effect=OSError("disk gone")
        ),
        caplog.at_level("ERROR", logger="app.services.backup.backup_service"),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert result["status"] == "success"
    assert result["pruned"] == []
    assert result["prune_error"] == "Pruning failed (OSError)"
    assert "disk gone" not in result["prune_error"]
    assert "disk gone" in caplog.text
    # The warning is persisted for the admin UI.
    assert (
        backup_config.get_settings(db_session)["last_result"]["prune_error"]
        == result["prune_error"]
    )


def test_prune_failure_does_not_fail_s3_backup(db_session, tmp_path, caplog):
    """S3 twin of the local prune-isolation test, with the same opacity contract."""
    backup_config.update_settings(
        db_session, destination_type="s3", destination=str(tmp_path), s3_bucket="backups"
    )

    with (
        mock.patch(
            "app.services.backup.backup_service.subprocess.run", side_effect=_pgdump_writes()
        ),
        mock.patch(
            "app.services.backup.backup_service._build_s3_client", return_value=_FakeS3Client()
        ),
        mock.patch(
            "app.services.backup.backup_service.prune_backups_s3",
            side_effect=RuntimeError("list denied"),
        ),
        caplog.at_level("ERROR", logger="app.services.backup.backup_service"),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert result["prune_error"] == "Pruning failed (RuntimeError)"
    assert "list denied" not in result["prune_error"]
    assert "list denied" in caplog.text


# =============================================================================
# Recovery companion (#243)
# =============================================================================
def _pgdump_and_gpg_writes(payload=b"FAKE PGDUMP DATA"):
    """Fake subprocess.run handling both pg_dump (stdout) and gpg (--output file)."""

    def fake_run(cmd, **kwargs):
        if cmd[0] == "pg_dump":
            out = kwargs.get("stdout")
            if out is not None:
                out.write(payload)
                out.flush()
        elif cmd[0] == "gpg":
            out_path = Path(cmd[cmd.index("--output") + 1])
            out_path.write_bytes(b"GPG ENCRYPTED")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    return fake_run


def test_recovery_readme_written_when_unencrypted(db_session, tmp_path):
    from app.core.config import settings as app_settings
    from app.services.backup import backup_recovery

    backup_config.update_settings(db_session, destination=str(tmp_path), encrypt=False)
    sentinel = "SENTINEL-ENCRYPTION-KEY-VALUE"

    with (
        mock.patch.object(app_settings, "ENCRYPTION_KEY", sentinel),
        mock.patch(
            "app.services.backup.backup_service.subprocess.run", side_effect=_pgdump_writes()
        ),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert result["recovery"] == {
        "status": "readme_written",
        "filename": backup_recovery.README_NAME,
    }
    readme = (tmp_path / backup_recovery.README_NAME).read_text()
    # The README names the keys + fingerprints but NEVER contains the values.
    assert "ENCRYPTION_KEY" in readme
    assert "JWT_SECRET_KEY" in readme
    assert sentinel not in readme
    assert backup_recovery.key_fingerprint(sentinel) in readme


def test_recovery_companion_written_when_encrypted(db_session, tmp_path):
    from app.services.backup import backup_recovery

    pass_file = tmp_path / ".pass"
    pass_file.write_text("hunter2\n")
    backup_config.update_settings(
        db_session, destination=str(tmp_path), encrypt=True, passphrase_file=str(pass_file)
    )

    with mock.patch(
        "app.services.backup.backup_service.subprocess.run", side_effect=_pgdump_and_gpg_writes()
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert result["encrypted"] is True
    assert result["recovery"] == {
        "status": "keys_included",
        "filename": backup_recovery.COMPANION_NAME,
    }
    assert (tmp_path / backup_recovery.COMPANION_NAME).is_file()
    # No plaintext staging file or README left beside the encrypted companion.
    assert list(tmp_path.glob("*.tmp")) == []
    assert not (tmp_path / backup_recovery.README_NAME).exists()


def test_recovery_companion_uploaded_to_s3(db_session, tmp_path):
    from app.services.backup import backup_recovery

    pass_file = tmp_path / ".pass"
    pass_file.write_text("hunter2\n")
    backup_config.update_settings(
        db_session,
        destination_type="s3",
        destination=str(tmp_path),
        s3_bucket="backups",
        s3_prefix="ot/",
        encrypt=True,
        passphrase_file=str(pass_file),
    )
    fake = _FakeS3Client()

    with (
        mock.patch(
            "app.services.backup.backup_service.subprocess.run",
            side_effect=_pgdump_and_gpg_writes(),
        ),
        mock.patch("app.services.backup.backup_service._build_s3_client", return_value=fake),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert ("backups", f"ot/{backup_recovery.COMPANION_NAME}") in fake.uploaded
    assert result["recovery"]["status"] == "keys_included"
    assert result["recovery"]["path"] == f"s3://backups/ot/{backup_recovery.COMPANION_NAME}"
    # Local scratch copy removed after upload.
    assert not (tmp_path / backup_recovery.COMPANION_NAME).exists()


def test_recovery_companion_failure_never_fails_backup(db_session, tmp_path):
    backup_config.update_settings(db_session, destination=str(tmp_path), encrypt=False)

    with (
        mock.patch(
            "app.services.backup.backup_service.subprocess.run", side_effect=_pgdump_writes()
        ),
        mock.patch(
            "app.services.backup.backup_recovery.write_readme",
            return_value={"status": "error", "error": "read-only fs"},
        ),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert result["recovery"]["status"] == "error"


def test_no_key_material_in_logs(db_session, tmp_path, caplog):
    from app.core.config import settings as app_settings

    pass_file = tmp_path / ".pass"
    pass_file.write_text("hunter2\n")
    backup_config.update_settings(
        db_session, destination=str(tmp_path), encrypt=True, passphrase_file=str(pass_file)
    )
    enc_sentinel = "SENTINEL-ENCRYPTION-KEY-VALUE"
    jwt_sentinel = "SENTINEL-JWT-SECRET-VALUE"

    with (
        caplog.at_level("DEBUG"),
        mock.patch.object(app_settings, "ENCRYPTION_KEY", enc_sentinel),
        mock.patch.object(app_settings, "JWT_SECRET_KEY", jwt_sentinel),
        mock.patch(
            "app.services.backup.backup_service.subprocess.run",
            side_effect=_pgdump_and_gpg_writes(),
        ),
    ):
        result = bs.perform_backup(db_session)

    assert result["ok"] is True
    assert enc_sentinel not in caplog.text
    assert jwt_sentinel not in caplog.text
    assert "hunter2" not in caplog.text
    # And key values never land in the persisted result either.
    raw = sss.get_setting(db_session, backup_config.KEY_LAST_RESULT)
    assert raw is not None
    assert enc_sentinel not in raw
    assert jwt_sentinel not in raw


# =============================================================================
# Run bookkeeping for metrics (#244): counters + last-success timestamp
# =============================================================================
def test_record_result_updates_counters_and_last_success(db_session):
    from app.models.system_settings import SystemSettings

    db_session.query(SystemSettings).filter(SystemSettings.key.like("backup.%")).delete(
        synchronize_session=False
    )
    with mock.patch("app.services.backup.backup_alerts.notify_backup_result"):
        bs._record_result(db_session, "2026-07-01T03:00:00+00:00", {"ok": True})
        bs._record_result(db_session, "2026-07-02T03:00:00+00:00", {"ok": True})
        bs._record_result(db_session, "2026-07-03T03:00:00+00:00", {"ok": False, "error": "x"})

    assert sss.get_setting_int(db_session, backup_config.KEY_RUNS_SUCCESS) == 2
    assert sss.get_setting_int(db_session, backup_config.KEY_RUNS_FAILURE) == 1
    # last_success_at stays on the last OK run; last_run_at moves with every run.
    assert (
        sss.get_setting(db_session, backup_config.KEY_LAST_SUCCESS_AT)
        == "2026-07-02T03:00:00+00:00"
    )
    assert sss.get_setting(db_session, backup_config.KEY_LAST_RUN_AT) == "2026-07-03T03:00:00+00:00"
