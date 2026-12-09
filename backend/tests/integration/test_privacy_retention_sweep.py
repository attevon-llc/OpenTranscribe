"""The privacy retention sweep against the real stores (issue #1132, plan 7.3).

One sweep covers: a stale profile (voiceprints erased, or the profile deleted), a stale profile
that is named on a held file (left alone), a consent record past ``retain_until`` (deleted) and one
before it (kept), an expired export (its object removed) and a lost one (failed), and closed and
open data subject requests. Needs the live stack.
"""

from __future__ import annotations

import io
import os
import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.core.config import settings
from app.db.base import SessionLocal
from app.models.media import MediaFile
from app.models.speaker import SpeakerProfile
from app.models.system_settings import SystemSettings
from app.services.minio_service import minio_client
from app.services.privacy import consent_record_queries
from app.services.privacy import dsr_queries
from app.services.privacy import export_queries
from app.services.privacy import profile_privacy_queries
from app.services.privacy import retention_steps
from tests.integration import privacy_lifecycle_world as pl

pytestmark = [
    pytest.mark.integration,
    pytest.mark.xdist_group("erasure_receipt_e2e"),
    pytest.mark.skipif(
        os.environ.get("SKIP_S3") == "True" or os.environ.get("SKIP_OPENSEARCH") == "True",
        reason="needs the live MinIO and OpenSearch",
    ),
]

NOW = datetime.now(UTC)
_KEYS = ("privacy.profile_inactivity_expiry_days", "privacy.profile_expiry_action")


def _set(db, key: str, value: str) -> None:
    row = db.query(SystemSettings).filter(SystemSettings.key == key).one_or_none()
    if row is None:
        db.add(SystemSettings(key=key, value=value))
    else:
        row.value = value
    db.commit()


@pytest.fixture
def life(monkeypatch):
    seeded = pl.seed("pret")
    db = SessionLocal()
    before = {
        r.key: r.value for r in db.query(SystemSettings).filter(SystemSettings.key.in_(_KEYS)).all()
    }
    db.close()
    yield seeded

    def restore() -> None:
        session = SessionLocal()
        try:
            for key in _KEYS:
                session.query(SystemSettings).filter(SystemSettings.key == key).delete()
                if key in before:
                    session.add(SystemSettings(key=key, value=before[key]))
            session.commit()
        finally:
            session.close()

    pl.cleanup_all(seeded, restore)


@pytest.fixture
def mine(life, monkeypatch):
    """Run the REAL repository queries but act only on this test's own rows.

    The sweep is host-wide by design; this suite runs against the shared dev database, so each
    selection is the real one with everything that is not ours filtered out afterwards.
    """

    def only(real, keep):
        def wrapper(*args, **kwargs):
            return [row for row in real(*args, **kwargs) if keep(row)]

        return wrapper

    p = retention_steps.profile_privacy_queries
    monkeypatch.setattr(
        p, "stale_profiles_batch", only(p.stale_profiles_batch, lambda i: i == life.profile_id)
    )
    state: dict[str, set[int]] = {"export_ids": set(), "request_ids": set(), "record_ids": set()}
    e, d, c = (
        retention_steps.export_queries,
        retention_steps.dsr_queries,
        retention_steps.consent_record_queries,
    )
    monkeypatch.setattr(
        e, "due_expiry_batch", only(e.due_expiry_batch, lambda r: int(r[0]) in state["export_ids"])
    )
    monkeypatch.setattr(
        e, "stale_running_batch", only(e.stale_running_batch, lambda i: i in state["export_ids"])
    )
    monkeypatch.setattr(
        d, "expired_closed_batch", only(d.expired_closed_batch, lambda i: i in state["request_ids"])
    )
    monkeypatch.setattr(
        c,
        "expired_records_batch",
        only(c.expired_records_batch, lambda i: i in state["record_ids"]),
    )
    return state


def _make_stale(profile_id: int, days: int = 400) -> None:
    db = SessionLocal()
    try:
        db.query(SpeakerProfile).filter(SpeakerProfile.id == profile_id).update(
            {"last_interaction_at": NOW - timedelta(days=days)}
        )
        db.commit()
    finally:
        db.close()


def test_expiry_is_off_until_the_setting_says_otherwise(life, mine, monkeypatch):
    queued = pl.capture_purges(monkeypatch)
    _make_stale(life.profile_id)

    result = retention_steps.expire_profiles(SessionLocal, NOW)

    assert result["status"] == "disabled" and queued == []
    assert pl.count_docs(pl.doc_ids(life)) == 3


def test_expiry_erases_the_voiceprints_and_keeps_the_profile(life, mine, monkeypatch):
    queued = pl.capture_purges(monkeypatch)
    db = SessionLocal()
    _set(db, "privacy.profile_inactivity_expiry_days", "365")
    _set(db, "privacy.profile_expiry_action", "erase_voiceprints")
    db.close()
    _make_stale(life.profile_id)

    result = retention_steps.expire_profiles(SessionLocal, NOW)
    assert (result["expired"], result["errors"]) == (1, 0)
    assert len(queued) == 1 and queued[0]["purge_reason"] == "retention"
    outcome = pl.run_queued_purge(queued)

    assert outcome.residual().ok
    assert pl.count_docs(pl.doc_ids(life)) == 0
    db = SessionLocal()
    try:
        profile = db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).one()
        assert profile.consent_state == "withdrawn"
        latest = consent_record_queries.latest_for_profile(db, life.profile_id)
        assert latest is not None and (latest.action, latest.method) == ("withdraw", "retention")
    finally:
        db.close()
    # Run again: the emptied profile is not selected a second time (``skip_erased``).
    queued.clear()
    assert retention_steps.expire_profiles(SessionLocal, NOW)["expired"] == 0
    assert queued == []


def test_expiry_can_delete_the_profile_instead(life, mine, monkeypatch):
    queued = pl.capture_purges(monkeypatch)
    db = SessionLocal()
    _set(db, "privacy.profile_inactivity_expiry_days", "365")
    _set(db, "privacy.profile_expiry_action", "delete_profile")
    db.close()
    _make_stale(life.profile_id)

    retention_steps.expire_profiles(SessionLocal, NOW)
    pl.run_queued_purge(queued)

    db = SessionLocal()
    try:
        assert db.query(SpeakerProfile).filter(SpeakerProfile.id == life.profile_id).count() == 0
    finally:
        db.close()
    assert pl.count_docs(pl.doc_ids(life)) == 0
    assert not pl.avatar_exists(life.world.avatar_key)


def test_a_profile_named_on_a_held_file_is_left_alone(life, monkeypatch):
    queued = pl.capture_purges(monkeypatch)
    db = SessionLocal()
    _set(db, "privacy.profile_inactivity_expiry_days", "365")
    db.query(MediaFile).filter(MediaFile.id == life.world.file_ids[0]).update({"legal_hold": True})
    db.commit()
    db.close()
    _make_stale(life.profile_id)

    db = SessionLocal()
    try:
        selected = profile_privacy_queries.stale_profiles_batch(db, NOW, None, 10_000)
    finally:
        db.close()
    assert life.profile_id not in selected, "a profile named on a held file must not be selected"
    assert queued == [] and pl.count_docs(pl.doc_ids(life)) == 3


def test_a_consent_record_goes_only_after_retain_until(life, mine):
    db = SessionLocal()
    try:
        ids = []
        for label in ("past", "future"):
            record = consent_record_queries.insert_record(
                db,
                subject_kind="profile",
                speaker_profile_id=life.profile_id,
                subject_uuid=uuid.UUID(life.profile_uuid),
                action="withdraw",
                purpose="cross_recording_identification",
                lawful_basis="consent",
                method="admin_recorded",
            )
            ids.append((label, int(record.id)))
        db.commit()
        # ``retain_until`` is the one column the guard lets the service set.
        for label, record_id in ids:
            delta = "-1 day" if label == "past" else "+30 days"
            db.execute(
                text(
                    "UPDATE voiceprint_consent_record SET retain_until = now() + CAST(:d AS interval) "
                    "WHERE id = :i"
                ),
                {"d": delta, "i": record_id},
            )
        db.commit()
        mine["record_ids"].update(i for _, i in ids)
    finally:
        db.close()

    retention_steps.delete_expired_consent_records(SessionLocal, NOW)

    db = SessionLocal()
    try:
        left = {
            int(r[0])
            for r in db.execute(
                text("SELECT id FROM voiceprint_consent_record WHERE id = ANY(:ids)"),
                {"ids": [i for _, i in ids]},
            )
        }
    finally:
        db.close()
    assert left == {dict(ids)["future"]}


def test_an_expired_export_loses_its_object_and_a_lost_job_fails(life, mine):
    key = f"exports/{uuid.uuid4()}/{uuid.uuid4()}.zip"
    minio_client.put_object(settings.MEDIA_BUCKET_NAME, key, io.BytesIO(b"zip"), 3)
    db = SessionLocal()
    try:
        ready, _ = export_queries.insert_or_get_active(
            db, user_id=life.world.user_id, scope="account"
        )
        export_queries.mark_running(db, ready.id)
        export_queries.mark_ready(
            db,
            ready.id,
            object_key=key,
            size_bytes=3,
            sha256="a" * 64,
            counts={},
            expires_at=NOW - timedelta(hours=1),
        )
        profile_job, _ = export_queries.insert_or_get_active(
            db,
            user_id=life.world.user_id,
            scope="profile",
            speaker_profile_id=life.profile_id,
        )
        db.execute(
            text("UPDATE privacy_export SET created_at = now() - interval '7 hours' WHERE id = :i"),
            {"i": profile_job.id},
        )
        db.commit()
        ready_id, lost_id = int(ready.id), int(profile_job.id)
        mine["export_ids"].update((ready_id, lost_id))
    finally:
        db.close()

    result = retention_steps.expire_exports(SessionLocal, NOW)

    assert result["errors"] == 0
    with pytest.raises(Exception, match="NoSuchKey|does not exist"):
        minio_client.stat_object(settings.MEDIA_BUCKET_NAME, key)
    db = SessionLocal()
    try:
        rows = {
            int(r[0]): str(r[1])
            for r in db.execute(
                text(
                    "SELECT id, status || ':' || coalesce(error_code, '') FROM privacy_export WHERE id = ANY(:i)"
                ),
                {"i": [ready_id, lost_id]},
            )
        }
    finally:
        db.close()
    assert rows == {ready_id: "expired:", lost_id: "failed:stale"}


def test_closed_requests_past_retain_until_are_deleted_and_open_ones_stay(life, mine):
    db = SessionLocal()
    try:
        common = {"kind": "export", "channel": "admin_recorded", "subject_reference": "ref"}
        due = NOW + timedelta(days=30)
        closed = dsr_queries.insert_request(
            db,
            **common,
            due_at=due,
            status="completed",
            completed_at=NOW,
            outcome="fulfilled",
            retain_until=NOW - timedelta(days=1),
        )
        still_open = dsr_queries.insert_request(db, **common, due_at=due)
        db.commit()
        closed_id, open_id = int(closed.id), int(still_open.id)
        mine["request_ids"].update((closed_id, open_id))
    finally:
        db.close()

    try:
        retention_steps.delete_expired_requests(SessionLocal, NOW)
        db = SessionLocal()
        try:
            left = {
                int(r[0])
                for r in db.execute(
                    text("SELECT id FROM data_subject_request WHERE id = ANY(:i)"),
                    {"i": [closed_id, open_id]},
                )
            }
        finally:
            db.close()
        assert left == {open_id}
    finally:
        db = SessionLocal()
        db.execute(text("DELETE FROM data_subject_request WHERE id = :i"), {"i": open_id})
        db.commit()
        db.close()
