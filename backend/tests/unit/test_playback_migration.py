"""The one-time playback migration: retire stored renditions, backfill profiles, page by cursor.

DEFECT THIS CATCHES: v0.8.0 stops serving ``.playback.m4a`` objects. An upgrade that left them (and
the ``playback_path`` that names them) would keep paying for storage nobody reads, and a migration
that paged by OFFSET, or that was not idempotent, would re-walk or re-delete on every boot. Needs
Postgres; object storage and ffprobe are faked at their module boundary.
"""

from __future__ import annotations

import contextlib
import uuid

import pytest

from app.engine_client.errors import EngineMediaError
from app.models.media import MediaFile
from app.services.playback import decision
from app.services.playback import queries
from app.tasks.playback import playback_migration as migration

pytestmark = pytest.mark.unit

_AVI = decision.MediaProbe(
    formats=frozenset({"avi"}), audio_codec="mp3", video_codec="mpeg4", duration=9.0
)


@pytest.fixture
def world(monkeypatch, db_session):
    class World:
        deleted: list[str] = []
        probes: list[str] = []
        chained: list[tuple[str, dict]] = []
        delete_fails: set[str] = set()

    world = World()
    world.deleted, world.probes, world.chained, world.delete_fails = [], [], [], set()

    @contextlib.contextmanager
    def _scope():
        yield db_session

    def _delete(key):
        if key in world.delete_fails:
            raise RuntimeError("storage refused")
        world.deleted.append(key)

    def _probe(url, **_kwargs):
        world.probes.append(url)
        return _AVI

    monkeypatch.setattr(migration, "session_scope", _scope)
    monkeypatch.setattr(migration, "delete_file", _delete)
    monkeypatch.setattr(migration, "probe_original", _probe)
    monkeypatch.setattr(
        migration, "get_internal_presigned_url", lambda key, **_k: f"http://m/{key}"
    )
    for task in (migration.retire_legacy_playback_renditions, migration.backfill_playback_profiles):
        monkeypatch.setattr(
            task,
            "apply_async",
            lambda *a, _t=task, **kw: world.chained.append((_t.name, kw.get("kwargs", {}))),
        )
    monkeypatch.setattr(migration, "_mark_done", lambda key, _d: world.chained.append((key, {})))
    return world


def _file(db, user, *, legacy: bool, profile=None) -> MediaFile:
    file_uuid = uuid.uuid4()
    key = f"user_{user.id}/{file_uuid.hex}/clip.avi"
    row = MediaFile(
        uuid=file_uuid,
        filename="clip.avi",
        title="clip",
        storage_path=key,
        playback_path=f"{key}.playback.m4a" if legacy else None,
        content_type="video/x-msvideo",
        file_size=1,
        status="completed",
        is_public=False,
        user_id=user.id,
        playback_profile=profile,
    )
    db.add(row)
    db.flush()
    return row


def test_a_legacy_rendition_is_deleted_its_path_cleared_and_its_profile_stored(
    world, db_session, normal_user
):
    row = _file(db_session, normal_user, legacy=True)
    rendition = row.playback_path
    db_session.commit()

    result = migration.retire_legacy_playback_renditions(batch_size=100)

    db_session.refresh(row)
    assert result == {"found": 1, "retired": 1, "failed": 0}
    assert world.deleted == [rendition]
    assert row.playback_path is None
    assert row.playback_profile is not None
    assert row.playback_profile["route"] == "hls_video"
    assert row.playback_profile["acodec"] == "mp3"
    assert row.storage_path  # the original is never touched


def test_a_second_run_finds_nothing_and_changes_nothing(world, db_session, normal_user):
    row = _file(db_session, normal_user, legacy=True)
    db_session.commit()
    migration.retire_legacy_playback_renditions(batch_size=100)
    world.deleted.clear()
    world.probes.clear()

    result = migration.retire_legacy_playback_renditions(batch_size=100)

    assert result == {"found": 0, "retired": 0, "failed": 0}
    assert world.deleted == [] and world.probes == []
    db_session.refresh(row)
    assert row.playback_path is None


def test_a_rendition_that_cannot_be_deleted_keeps_its_path_for_the_next_boot(
    world, db_session, normal_user
):
    row = _file(db_session, normal_user, legacy=True)
    world.delete_fails.add(row.playback_path)
    db_session.commit()

    result = migration.retire_legacy_playback_renditions(batch_size=100)

    db_session.refresh(row)
    assert result == {"found": 1, "retired": 0, "failed": 1}
    assert row.playback_path is not None


def test_an_unprobeable_original_still_retires_the_rendition_and_leaves_the_profile_null(
    world, db_session, normal_user, monkeypatch
):
    def _boom(_url, **_kwargs):
        raise EngineMediaError("not media")

    monkeypatch.setattr(migration, "probe_original", _boom)
    row = _file(db_session, normal_user, legacy=True)
    db_session.commit()

    migration.retire_legacy_playback_renditions(batch_size=100)

    db_session.refresh(row)
    assert row.playback_path is None
    assert row.playback_profile is None


def test_a_row_that_was_re_rendered_meanwhile_is_not_cleared(world, db_session, normal_user):
    row = _file(db_session, normal_user, legacy=True)
    old = str(row.playback_path)
    db_session.commit()
    row.playback_path = f"{old}.new"
    db_session.commit()

    assert queries.clear_legacy_rendition(db_session, row.id, old, {"v": 1}) is False
    db_session.refresh(row)
    assert row.playback_path == f"{old}.new"


def test_the_walk_pages_by_cursor_over_250_rows_and_finishes_with_the_backfill(
    world, db_session, normal_user
):
    rows = [_file(db_session, normal_user, legacy=True) for _ in range(250)]
    db_session.commit()
    ids = sorted(r.id for r in rows)

    after = 0
    seen: list[int] = []
    for _ in range(5):
        world.chained.clear()
        result = migration.retire_legacy_playback_renditions(batch_size=100, after_id=after)
        seen.append(result["found"])
        name, kwargs = world.chained[0]
        if name != "media.retire_legacy_playback_renditions":
            break
        after = kwargs["after_id"]
        assert after in ids

    assert seen == [100, 100, 50]
    assert [name for name, _ in world.chained] == [
        "playback_legacy_retire_done",
        "media.backfill_playback_profiles",
    ]
    assert len(world.deleted) == 250
    assert db_session.query(MediaFile).filter(MediaFile.playback_path.is_not(None)).count() == 0


def test_the_backfill_probes_only_files_without_a_profile(world, db_session, normal_user):
    bare = _file(db_session, normal_user, legacy=False)
    done = _file(db_session, normal_user, legacy=False, profile={"v": 1, "route": "direct"})
    db_session.commit()

    result = migration.backfill_playback_profiles(batch_size=100)

    db_session.refresh(bare)
    db_session.refresh(done)
    assert result == {"found": 1, "stored": 1, "failed": 0}
    assert bare.playback_profile is not None
    assert bare.playback_profile["route"] == "hls_video"
    assert done.playback_profile == {"v": 1, "route": "direct"}
    assert world.probes == [f"http://m/{bare.storage_path}"]


def test_the_backfill_never_overwrites_a_profile_a_pipeline_run_stored_meanwhile(
    world, db_session, normal_user
):
    row = _file(db_session, normal_user, legacy=False, profile={"v": 1, "route": "direct"})
    db_session.commit()

    assert (
        queries.store_profile_if_missing(db_session, row.id, {"v": 1, "route": "hls_video"})
        is False
    )
    db_session.refresh(row)
    assert row.playback_profile is not None
    assert row.playback_profile["route"] == "direct"


# --------------------------------------------------------------------------- startup dispatch


@pytest.fixture
def startup(monkeypatch):
    import app.core.constants.playback as playback_constants

    class Startup:
        done: set[str] = set()
        engine = True
        claimed = True
        dispatched: list[str] = []
        retire_key = playback_constants.PLAYBACK_LEGACY_RETIRE_DONE_KEY
        backfill_key = playback_constants.PLAYBACK_PROFILE_BACKFILL_DONE_KEY

    state = Startup()
    state.done, state.dispatched = set(), []

    def _dispatch(task_name: str):
        state.dispatched.append(task_name)
        return type("R", (), {"id": "x"})()

    monkeypatch.setattr(
        "app.tasks.media.thumbnail_migration.one_time_pass_done", lambda k: k in state.done
    )
    monkeypatch.setattr("app.utils.boot_once.run_once_per_boot", lambda _s: state.claimed)
    monkeypatch.setattr("app.engine_client.playback.playback_available", lambda: state.engine)
    for task in (migration.retire_legacy_playback_renditions, migration.backfill_playback_profiles):
        monkeypatch.setattr(
            task,
            "apply_async",
            lambda *a, _t=task, **k: _dispatch(_t.name),
        )
    return state


def test_with_an_engine_the_retirement_starts_and_chains_the_backfill(startup):
    from app.startup.maintenance import _dispatch_playback_passes

    _dispatch_playback_passes()

    assert startup.dispatched == ["media.retire_legacy_playback_renditions"]


def test_without_playback_in_the_engine_only_the_backfill_runs_and_renditions_stay(startup):
    from app.startup.maintenance import _dispatch_playback_passes

    startup.engine = False
    _dispatch_playback_passes()
    assert startup.dispatched == ["media.backfill_playback_profiles"]

    startup.dispatched.clear()
    startup.done.add(startup.backfill_key)
    _dispatch_playback_passes()
    assert startup.dispatched == []


def test_nothing_is_dispatched_once_both_passes_are_done_or_another_replica_claimed_it(startup):
    from app.startup.maintenance import _dispatch_playback_passes

    startup.claimed = False
    _dispatch_playback_passes()
    startup.claimed = True
    startup.done.update({startup.retire_key, startup.backfill_key})
    _dispatch_playback_passes()

    assert startup.dispatched == []
