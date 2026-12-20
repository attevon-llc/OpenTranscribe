"""Avatar key swap: unique keys, the replaced key returned, and no delete of a live or absent key."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.exceptions import StorageError
from app.services.speakers import speaker_avatar_service as svc
from app.services.storage import objects


def test_every_upload_gets_its_own_key_under_the_profile_prefix():
    keys = {svc.new_avatar_key(3, "puid", "png") for _ in range(50)}

    assert len(keys) == 50
    assert all(k.startswith("avatars/3/puid/") and k.endswith(".png") for k in keys)


@pytest.fixture
def swap_env(monkeypatch):
    env = SimpleNamespace(profile=SimpleNamespace(avatar_path="avatars/1/p/old.png"), touched=[])
    monkeypatch.setattr(svc, "profile_for_update", lambda _db, _pid: env.profile)
    monkeypatch.setattr(
        svc, "touch_profile_interaction", lambda _db, pid, kind: env.touched.append((pid, kind))
    )
    env.db = SimpleNamespace(commits=0)
    env.db.commit = lambda: setattr(env.db, "commits", env.db.commits + 1)
    return env


def test_swap_points_the_row_at_the_new_key_and_returns_the_replaced_one(swap_env):
    previous = svc.swap_avatar_path(swap_env.db, 11, "avatars/1/p/new.png")

    assert previous == "avatars/1/p/old.png"
    assert swap_env.profile.avatar_path == "avatars/1/p/new.png"
    assert swap_env.touched == [(11, "human_edit")]
    assert swap_env.db.commits == 1


def test_clearing_an_avatar_returns_the_key_to_delete_and_sets_none(swap_env):
    assert svc.swap_avatar_path(swap_env.db, 11, None) == "avatars/1/p/old.png"
    assert swap_env.profile.avatar_path is None


def test_swap_on_a_profile_without_an_avatar_replaces_nothing(swap_env):
    swap_env.profile.avatar_path = None

    assert svc.swap_avatar_path(swap_env.db, 11, "avatars/1/p/new.png") is None


@pytest.fixture
def deleted(monkeypatch):
    keys: list[str] = []
    monkeypatch.setattr(objects, "delete_file", keys.append)
    return keys


def test_delete_removes_the_replaced_object(deleted):
    svc.delete_avatar_object("avatars/1/p/old.png", current="avatars/1/p/new.png")

    assert deleted == ["avatars/1/p/old.png"]


@pytest.mark.parametrize(
    ("key", "current"),
    [(None, None), ("", "x"), ("avatars/1/p/same.png", "avatars/1/p/same.png")],
)
def test_delete_never_touches_a_missing_key_or_the_live_one(deleted, key, current):
    svc.delete_avatar_object(key, current=current)

    assert deleted == []


def test_a_storage_failure_on_delete_is_logged_and_not_raised(monkeypatch, caplog):
    def boom(_key):
        raise StorageError("down")

    monkeypatch.setattr(objects, "delete_file", boom)

    svc.delete_avatar_object("avatars/1/p/old.png")

    assert "Failed to delete superseded avatar object avatars/1/p/old.png" in caplog.text
