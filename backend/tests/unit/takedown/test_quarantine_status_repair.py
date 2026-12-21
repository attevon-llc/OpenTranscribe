"""Files knocked out of ``QUARANTINED`` before the status state machine get it back (D-047).

Before every pipeline status write went through ``apply_processing_status``, ten direct writes
(retry reset, orphan restart and mark, unconfirmed cancel, URL staging, transcript re-import,
upload onto an existing row, presigned complete, YouTube DOWNLOADING/PENDING) overwrote the
display status of a quarantined file. Such a row keeps ``is_quarantined`` but shows another
status, and ``release_file`` restores ``pre_quarantine_status`` only when the status still reads
``QUARANTINED``: the release kept the stale status and threw the recorded one away.

The startup repair puts ``QUARANTINED`` back and keeps the recorded prior status, or records the
shown one when none was recorded. It never clears a takedown flag, never touches a file that is
not quarantined, and a second pass changes nothing. Real Postgres.
"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.takedown.quarantine_status_repair import repair_quarantine_status
from tests.fixtures.media_rows import add_media_file

pytestmark = pytest.mark.unit


def _row(db: Session, owner_id: int, **columns) -> MediaFile:
    return add_media_file(db, owner_id, prefix="d047", **columns)


def _reload(db: Session, row: MediaFile) -> MediaFile:
    db.expire_all()
    stored = db.get(MediaFile, row.id)
    assert stored is not None
    return stored


def test_a_drifted_row_shows_quarantined_again_and_keeps_its_recorded_status(
    db_session, normal_user
):
    drifted = _row(
        db_session,
        normal_user.id,
        is_quarantined=True,
        status=FileStatus.PROCESSING,
        pre_quarantine_status=FileStatus.COMPLETED.value,
    )

    repaired = repair_quarantine_status(db_session)

    stored = _reload(db_session, drifted)
    assert drifted.id in repaired
    assert stored.status == FileStatus.QUARANTINED
    assert stored.pre_quarantine_status == FileStatus.COMPLETED.value
    assert stored.is_quarantined is True


def test_a_drifted_row_with_no_recorded_status_records_the_one_it_showed(db_session, normal_user):
    drifted = _row(
        db_session,
        normal_user.id,
        is_quarantined=True,
        status=FileStatus.PENDING,
        pre_quarantine_status=None,
    )

    repair_quarantine_status(db_session)

    stored = _reload(db_session, drifted)
    assert stored.status == FileStatus.QUARANTINED
    assert stored.pre_quarantine_status == FileStatus.PENDING.value
    assert stored.is_quarantined is True


def test_rows_that_did_not_drift_are_left_alone(db_session, normal_user):
    held = _row(
        db_session,
        normal_user.id,
        is_quarantined=True,
        status=FileStatus.QUARANTINED,
        pre_quarantine_status=FileStatus.COMPLETED.value,
    )
    free = _row(db_session, normal_user.id, status=FileStatus.PROCESSING)
    hold_only = _row(db_session, normal_user.id, legal_hold=True, status=FileStatus.ERROR)

    repaired = repair_quarantine_status(db_session)

    assert not {held.id, free.id, hold_only.id} & set(repaired)
    assert _reload(db_session, held).pre_quarantine_status == FileStatus.COMPLETED.value
    assert _reload(db_session, free).status == FileStatus.PROCESSING
    assert _reload(db_session, free).pre_quarantine_status is None
    stored_hold = _reload(db_session, hold_only)
    assert stored_hold.status == FileStatus.ERROR
    assert stored_hold.is_quarantined is False


def test_a_second_pass_changes_nothing(db_session, normal_user):
    drifted = _row(db_session, normal_user.id, is_quarantined=True, status=FileStatus.ORPHANED)

    first = repair_quarantine_status(db_session)
    second = repair_quarantine_status(db_session)

    assert drifted.id in first
    assert drifted.id not in second
    stored = _reload(db_session, drifted)
    assert stored.status == FileStatus.QUARANTINED
    assert stored.pre_quarantine_status == FileStatus.ORPHANED.value


def test_batches_walk_every_drifted_row_in_id_order(db_session, normal_user):
    """R2: bounded batches; a full batch is followed by the next one, not by a stop."""
    drifted = [
        _row(db_session, normal_user.id, is_quarantined=True, status=FileStatus.PENDING)
        for _ in range(5)
    ]

    repaired = repair_quarantine_status(db_session, batch_size=2)

    assert [row.id for row in drifted] == [i for i in repaired if i in {r.id for r in drifted}]
    for row in drifted:
        assert _reload(db_session, row).status == FileStatus.QUARANTINED


@pytest.mark.parametrize("elected", [True, False])
def test_the_startup_pass_runs_the_repair_only_when_elected(monkeypatch, elected):
    import asyncio

    from app.startup import maintenance

    calls: list[str] = []

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(maintenance.asyncio, "sleep", no_wait)
    monkeypatch.setattr("app.utils.boot_once.run_once_per_boot", lambda step: elected)
    monkeypatch.setattr(maintenance, "_repair_quarantine_status", lambda: calls.append("repair"))

    asyncio.run(maintenance._run_quarantine_status_repair())

    assert calls == (["repair"] if elected else [])
