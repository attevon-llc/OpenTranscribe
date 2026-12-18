"""The privacy retention sweep: cutoffs, bounds, step isolation, off = no-op (issue #1132, plan 7.3).

Pure orchestration over the repositories, which are replaced by recorders here; what the
repositories select is pinned by the query-plan tests and ``tests/integration/
test_privacy_retention_sweep.py`` (wave run).
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.exceptions import StorageError
from app.services.privacy import retention_steps as steps
from app.services.system import system_settings_service

NOW = datetime(2026, 12, 9, 5, 35, tzinfo=UTC)


class FakeSession:
    def __init__(self, log: list[str]):
        self.log = log

    def merge(self, profile: Any, *, load: bool = True) -> Any:
        assert load is False  # the batch already read the row: no statement per profile
        return profile

    def commit(self) -> None:
        self.log.append("commit")

    def rollback(self) -> None:
        self.log.append("rollback")

    def close(self) -> None:
        self.log.append("close")


@pytest.fixture
def world(monkeypatch):
    log: list[str] = []
    w = SimpleNamespace(
        log=log,
        settings={"days": 0, "action": "erase_voiceprints"},
        stale_calls=[],
        stale_ids=[11, 12, 13],
        expired=[],
        deleted=[],
        fail_on=set(),
    )
    monkeypatch.setattr(
        system_settings_service, "get_setting_int", lambda db, key, default=0: w.settings["days"]
    )
    monkeypatch.setattr(
        system_settings_service, "get_setting", lambda db, key, default=None: w.settings["action"]
    )

    def stale(db, cutoff, after_id, limit, *, skip_erased=False):
        w.stale_calls.append({"cutoff": cutoff, "limit": limit, "skip_erased": skip_erased})
        return list(w.stale_ids)

    monkeypatch.setattr(steps.profile_privacy_queries, "stale_profiles_batch", stale)
    monkeypatch.setattr(
        steps.profile_privacy_queries,
        "profiles_by_ids",
        lambda db, ids: [SimpleNamespace(id=i, kind="profile") for i in ids],
    )

    def expire(db, profile):
        if profile.id in w.fail_on:
            raise RuntimeError("broker down")
        w.expired.append(profile.id)

    def delete(db, profile, *, actor, reason, **kw):
        assert actor is None
        w.deleted.append((profile.id, reason))

    monkeypatch.setattr(steps.profile_lifecycle, "expire_profile_voiceprints", expire)
    monkeypatch.setattr(steps.profile_lifecycle, "delete_profile", delete)
    w.factory = lambda: FakeSession(log)
    return w


def test_everything_is_off_by_default_and_the_profile_step_reads_nothing(world):
    assert steps.expire_profiles(world.factory, NOW) == {
        "status": "disabled",
        "expired": 0,
        "errors": 0,
    }
    assert world.stale_calls == [] and world.expired == []


def test_the_cutoff_is_now_minus_the_setting_and_the_batch_is_bounded(world):
    world.settings["days"] = 365
    steps.expire_profiles(world.factory, NOW)

    (call,) = world.stale_calls
    assert call["cutoff"] == NOW - timedelta(days=365)
    assert call["limit"] == steps.BATCH == 200


def test_erase_voiceprints_keeps_the_profile_and_skips_ones_already_erased(world):
    world.settings["days"] = 365
    result = steps.expire_profiles(world.factory, NOW)

    assert world.expired == [11, 12, 13] and world.deleted == []
    assert world.stale_calls[0]["skip_erased"] is True
    assert (result["status"], result["expired"], result["errors"]) == ("ok", 3, 0)


def test_delete_profile_deletes_as_the_schedule_not_as_a_person(world):
    world.settings.update(days=365, action="delete_profile")
    steps.expire_profiles(world.factory, NOW)

    assert world.deleted == [(11, "retention"), (12, "retention"), (13, "retention")]
    assert world.stale_calls[0]["skip_erased"] is False  # a withdrawn profile still expires


def test_one_profile_failing_does_not_stop_the_others_and_is_counted(world):
    world.settings["days"] = 365
    world.fail_on = {12}
    result = steps.expire_profiles(world.factory, NOW)

    assert world.expired == [11, 13]
    assert (result["expired"], result["errors"]) == (2, 1)
    assert "rollback" in world.log


def test_expired_consent_records_are_deleted_in_one_bounded_batch(monkeypatch, world):
    seen: dict[str, Any] = {}
    monkeypatch.setattr(
        steps.consent_record_queries,
        "expired_records_batch",
        lambda db, now, limit: seen.update(now=now, limit=limit) or [5, 6],
    )
    monkeypatch.setattr(
        steps.consent_record_queries,
        "delete_expired_records",
        lambda db, ids: seen.update(ids=ids) or len(ids),
    )
    assert steps.delete_expired_consent_records(world.factory, NOW) == {
        "status": "ok",
        "deleted": 2,
    }
    assert seen == {"now": NOW, "limit": 200, "ids": [5, 6]}


def test_an_export_row_is_expired_only_after_its_archive_is_verifiably_gone(monkeypatch, world):
    import app.services.storage.objects as objects_minio_service

    removed: list[str] = []
    marked: list[int] = []

    def delete_file(key: str) -> None:
        removed.append(key)
        if key == "exports/u/b.zip":
            raise StorageError("Error deleting file: some object versions remain")

    monkeypatch.setattr(objects_minio_service, "delete_file", delete_file)
    monkeypatch.setattr(
        steps.export_queries,
        "due_expiry_batch",
        lambda db, now, limit: [
            (1, "exports/u/a.zip"),
            (2, "exports/u/b.zip"),
            (3, "exports/u/c.zip"),
        ],
    )

    def mark_expired_batch(db, export_ids):
        marked.extend(export_ids)
        return len(export_ids)

    monkeypatch.setattr(steps.export_queries, "mark_expired_batch", mark_expired_batch)
    stale: dict[str, Any] = {}
    monkeypatch.setattr(
        steps.export_queries,
        "stale_running_batch",
        lambda db, cutoff, limit: stale.update(cutoff=cutoff, limit=limit) or [9, 10],
    )
    monkeypatch.setattr(
        steps.export_queries,
        "mark_failed_batch",
        lambda db, ids, code: stale.update(ids=ids, code=code) or len(ids),
    )

    result = steps.expire_exports(world.factory, NOW)

    assert removed == ["exports/u/a.zip", "exports/u/b.zip", "exports/u/c.zip"]
    assert marked == [1, 3]  # b's archive survived: its row stays ``ready`` for the next run
    assert (result["expired"], result["errors"], result["failed_stale"]) == (2, 1, 2)
    assert stale == {
        "cutoff": NOW - timedelta(hours=6),
        "limit": 200,
        "ids": [9, 10],
        "code": "stale",
    }


def test_closed_requests_past_retain_until_are_deleted(monkeypatch, world):
    got: dict[str, Any] = {}
    monkeypatch.setattr(
        steps.dsr_queries,
        "expired_closed_batch",
        lambda db, now, limit: got.update(limit=limit) or [1, 2, 3],
    )
    monkeypatch.setattr(steps.dsr_queries, "delete_batch", lambda db, ids: len(ids))
    assert steps.delete_expired_requests(world.factory, NOW) == {"status": "ok", "deleted": 3}
    assert got["limit"] == 200


def test_a_failing_step_is_reported_and_the_later_steps_still_run(monkeypatch, world):
    ran: list[str] = []

    def boom(factory, now):
        raise RuntimeError("database gone")

    def recorder(name):
        def step(factory, now):
            ran.append(name)
            return {"status": "ok"}

        return step

    monkeypatch.setattr(
        steps,
        "STEPS",
        (
            ("profiles", boom),
            ("consent_records", recorder("consent_records")),
            ("exports", recorder("exports")),
            ("requests", recorder("requests")),
        ),
    )
    results = steps.run_sweep(world.factory, NOW)

    assert results["profiles"] == {"status": "error"}
    assert ran == ["consent_records", "exports", "requests"]


def test_the_sweep_runs_the_four_steps_in_the_documented_order():
    assert [name for name, _ in steps.STEPS] == [
        "profiles",
        "consent_records",
        "exports",
        "requests",
    ]
