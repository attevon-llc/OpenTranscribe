"""The storage orphan sweep body: refusals, grace period, dry run, and the pre-delete recheck."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.services.storage import client as storage_client
from app.services.storage import storage_versions
from app.tasks.storage import storage_orphan_sweep_task as sweep

OLD = datetime.now(UTC) - timedelta(days=3)


def _obj(user: int, file_id: int, name: str = "original.mp4", *, modified=OLD, size: int = 10):
    return SimpleNamespace(
        object_name=f"user_{user}/file_{file_id}/{name}", size=size, last_modified=modified
    )


class _Client:
    def __init__(self, objects):
        self.objects = objects

    def list_objects(self, bucket, prefix="", recursive=False):
        return iter(self.objects)


@pytest.fixture
def env(monkeypatch):
    e = SimpleNamespace(valid={1, 2, 3}, present_late=set(), removed=[], client=_Client([]))
    monkeypatch.setattr(sweep, "_get_all_file_ids_from_db", lambda: e.valid)
    monkeypatch.setattr(
        sweep, "_file_ids_present", lambda ids: [i for i in ids if i in e.present_late]
    )
    monkeypatch.setattr(
        storage_versions, "remove_completely", lambda _c, _b, names=None: e.removed.extend(names)
    )

    def install(objects):
        e.client = _Client(objects)
        monkeypatch.setattr(storage_client, "minio_client", e.client, raising=False)

    e.install = install
    return e


def _live_objects():
    # 100 live objects keep the orphan share well under the ratio guard.
    return [_obj(1, 1, f"part{i}") for i in range(100)]


def test_only_old_unreferenced_files_are_removed(env):
    env.install([*_live_objects(), _obj(9, 77, "a"), _obj(9, 77, "b")])

    result = sweep.run_storage_orphan_sweep(dry_run=False)

    assert sorted(env.removed) == ["user_9/file_77/a", "user_9/file_77/b"]
    assert (result["deleted_files"], result["deleted_objects"]) == (1, 2)
    assert result["refused"] is None


def test_dry_run_reports_orphans_and_deletes_nothing(env):
    env.install([*_live_objects(), _obj(9, 77)])

    result = sweep.run_storage_orphan_sweep(dry_run=True)

    assert result["orphan_files"] == 1 and result["orphans"][0]["file_id"] == 77
    assert env.removed == []
    assert result["deleted_objects"] == 0


def test_a_group_with_a_young_object_is_skipped_whole(env):
    young = datetime.now(UTC) - timedelta(seconds=60)
    env.install([*_live_objects(), _obj(9, 77, "old"), _obj(9, 77, "new", modified=young)])

    result = sweep.run_storage_orphan_sweep(dry_run=False)

    assert env.removed == []
    assert result["skipped_recent_files"] == 1 and result["orphan_files"] == 0


def test_an_object_of_unknown_age_is_kept(env):
    env.install([*_live_objects(), _obj(9, 77, modified=None)])

    sweep.run_storage_orphan_sweep(dry_run=False)

    assert env.removed == []


def test_a_row_that_reappears_before_the_delete_keeps_its_objects(env):
    env.install([*_live_objects(), _obj(9, 77)])
    env.present_late = {77}

    result = sweep.run_storage_orphan_sweep(dry_run=False)

    assert env.removed == []
    assert result["rechecked_present"] >= 1 and result["orphan_files"] == 0


def test_an_empty_database_refuses_even_with_force(env):
    env.valid = set()
    env.install([_obj(9, 77)])

    result = sweep.run_storage_orphan_sweep(dry_run=False, force=True)

    assert result["refused"] == "empty_valid_set"
    assert env.removed == []


def test_a_large_share_of_orphans_needs_force(env):
    env.install([_obj(1, 1), *[_obj(9, 100 + i) for i in range(60)]])

    refused = sweep.run_storage_orphan_sweep(dry_run=False)
    assert refused["refused"] == "ratio_guard" and env.removed == []

    forced = sweep.run_storage_orphan_sweep(dry_run=False, force=True)
    assert forced["refused"] is None and forced["deleted_files"] == 60


def test_keys_outside_the_file_layout_are_never_listed(env):
    stray = SimpleNamespace(object_name="user_1/youtube_abc/thumb.jpg", size=1, last_modified=OLD)
    media = SimpleNamespace(object_name="media/x.mp4", size=1, last_modified=OLD)
    env.install([*_live_objects(), stray, media])

    result = sweep.run_storage_orphan_sweep(dry_run=False)

    assert env.removed == [] and result["orphan_files"] == 0
    assert result["total_objects"] == 100


def test_a_listing_failure_is_a_fixed_error_code(env, monkeypatch):
    class Broken:
        def list_objects(self, *a, **k):
            raise RuntimeError("secret endpoint down")

    monkeypatch.setattr(storage_client, "minio_client", Broken(), raising=False)

    result = sweep.run_storage_orphan_sweep(dry_run=False)

    assert result["error"] == "storage_listing_failed"
    assert "secret" not in str(result)
