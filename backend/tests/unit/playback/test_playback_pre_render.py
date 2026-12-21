"""Stored playback renders (``playback.storage_mode = pre_render``): render, store, link, clean up.

DEFECT THIS CATCHES: a stored render that is linked before every object is in the bucket (a player
would 404 half-way), one that outlives its file (objects nobody can delete), a task that sleeps a
worker for hours on the engine instead of retrying, a backfill that renders what needs no
conversion or walks the library by OFFSET, and a render made at an old ``max_height`` that is
kept (and served) after the admin changed it. Needs Postgres; the engine and object storage are faked
at their module boundary.
"""

from __future__ import annotations

import contextlib
import uuid

import pytest
from celery.exceptions import Retry

import app.core.constants.playback as playback_constants
import app.services.storage.objects as objects_minio_service
from app.engine_client import playback as engine_playback
from app.models.media import MediaFile
from app.services.playback import pre_render_service as service
from app.services.playback import pre_render_storage as storage
from app.services.playback import queries
from app.services.playback import settings as playback_settings
from app.services.playback.decision import PlaybackRoute
from app.services.system import system_settings_service
from app.tasks.playback import playback_pre_render as tasks

pytestmark = pytest.mark.unit

_HLS_PROFILE = {"v": 1, "route": "hls_video", "route_no_video": "hls_audio"}
_DIRECT_PROFILE = {"v": 1, "route": "direct"}
_HEIGHT = playback_constants.DEFAULT_PLAYBACK_MAX_HEIGHT


def _rendered(route="hls_video", max_height=_HEIGHT, track=1, segments=3) -> dict:
    """A profile whose stored render was made for ``route`` at ``max_height`` on ``track``."""
    record = storage.render_record(PlaybackRoute(route), max_height, track, segments)
    return {**_HLS_PROFILE, "render": record}


class Engine:
    """A fake engine: what it was asked, and the progress it reports."""

    def __init__(self) -> None:
        self.registered: list[tuple[str, engine_playback.SessionSpec]] = []
        self.closed: list[str] = []
        self.progress = engine_playback.RenderProgress("rendering", 1, 3)
        self.busy = False
        self.objects = {
            "main.m3u8": b"#EXTM3U",
            "init.mp4": b"init",
            **{f"seg/{n}.m4s": f"seg{n}".encode() for n in range(3)},
        }


class Storage:
    """Fake object storage: what was uploaded, in order, and what was deleted."""

    def __init__(self) -> None:
        self.uploaded: list[str] = []
        self.deleted_prefixes: list[str] = []
        self.deleted_objects: list[str] = []
        self.on_upload = lambda key: None


@pytest.fixture
def engine(monkeypatch) -> Engine:
    fake = Engine()

    def _register(sid, spec):
        if fake.busy:
            raise engine_playback.PlaybackBusyError
        fake.registered.append((sid, spec))

    monkeypatch.setattr(engine_playback, "register_render", _register)
    monkeypatch.setattr(engine_playback, "render_progress", lambda _sid: fake.progress)
    monkeypatch.setattr(engine_playback, "read_rendered", lambda _sid, path: fake.objects[path])
    monkeypatch.setattr(engine_playback, "close_session", fake.closed.append)
    return fake


@pytest.fixture
def bucket(monkeypatch) -> Storage:
    fake = Storage()

    def _upload(_data, _size, key, _content_type):
        fake.uploaded.append(key)
        fake.on_upload(key)
        return key

    monkeypatch.setattr(objects_minio_service, "upload_file", _upload)
    monkeypatch.setattr(objects_minio_service, "delete_prefix", fake.deleted_prefixes.append)
    monkeypatch.setattr(objects_minio_service, "delete_file", fake.deleted_objects.append)
    monkeypatch.setattr(
        service, "get_internal_presigned_url", lambda key, expires: f"http://s/{key}"
    )
    return fake


@pytest.fixture
def own_session(monkeypatch, db_session):
    @contextlib.contextmanager
    def _scope():
        yield db_session
        db_session.commit()

    monkeypatch.setattr(service, "session_scope", _scope)
    monkeypatch.setattr(tasks, "session_scope", _scope)


@pytest.fixture
def sent(monkeypatch) -> list[tuple[str, tuple, dict]]:
    calls: list[tuple[str, tuple, dict]] = []
    monkeypatch.setattr(
        service.celery_app,
        "send_task",
        lambda name, args=(), **kwargs: calls.append((name, tuple(args), kwargs)),
    )
    return calls


def _file(db_session, user, profile=_HLS_PROFILE, **fields) -> MediaFile:
    file_uuid = uuid.uuid4()
    media_file = MediaFile(
        uuid=file_uuid,
        filename="clip.avi",
        title="clip",
        storage_path=f"user_{user.id}/{file_uuid.hex}/clip.avi",
        content_type="video/x-msvideo",
        file_size=1,
        status="completed",
        is_public=False,
        user_id=user.id,
        playback_profile=profile,
        audio_stream_index=1,
        **fields,
    )
    db_session.add(media_file)
    db_session.commit()
    return media_file


@pytest.fixture
def row(db_session, normal_user) -> MediaFile:
    return _file(db_session, normal_user)


# ------------------------------------------------------------------------------------ storage


def test_a_stored_render_is_named_by_its_playlist_and_a_legacy_object_is_not():
    key = "user_1/abc/clip.avi"

    assert storage.playlist_key(key) == "user_1/abc/clip.avi.hls/main.m3u8"
    assert storage.is_stored_render(storage.playlist_key(key))
    assert not storage.is_stored_render("user_1/abc/clip.playback.m4a")
    assert not storage.is_stored_render(None)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("bytes=2-5", (2, 4)),
        ("bytes=8-", (8, 2)),
        ("bytes=-3", (7, 3)),
        ("bytes=4-400", (4, 6)),
        ("bytes=10-", None),
        ("bytes=5-2", None),
        ("bytes=-", None),
        ("items=0-1", None),
        (None, None),
    ],
)
def test_a_stored_part_honours_one_satisfiable_range_and_ignores_the_rest(header, expected):
    """RFC 9110 section 14.2: a Range the server cannot use is ignored, the whole object sent."""
    assert storage._byte_range(header, 10) == expected


def test_deleting_the_artifact_of_a_stored_render_removes_the_whole_prefix(bucket):
    storage.delete_playback_artifact("user_1/abc/clip.avi.hls/main.m3u8")
    storage.delete_playback_artifact("user_1/abc/clip.playback.m4a")

    assert bucket.deleted_prefixes == ["user_1/abc/clip.avi.hls/"]
    assert bucket.deleted_objects == ["user_1/abc/clip.playback.m4a"]


# ------------------------------------------------------------------------------------ advance


def test_a_step_registers_the_render_a_viewer_would_get_and_reports_it_pending(
    row, engine, bucket, own_session, db_session
):
    outcome = service.advance(str(row.uuid))

    assert (outcome.step, outcome.done, outcome.total) == (service.Step.PENDING, 1, 3)
    ((sid, spec),) = engine.registered
    assert sid == str(row.uuid)
    assert (spec.route, spec.max_height, spec.audio_stream_index, spec.video_encoder) == (
        "hls_video",
        playback_constants.DEFAULT_PLAYBACK_MAX_HEIGHT,
        1,
        "auto",
    )
    assert bucket.uploaded == []
    db_session.refresh(row)
    assert row.playback_path is None


def test_a_finished_render_is_stored_playlist_last_then_linked(
    row, engine, bucket, own_session, db_session
):
    engine.progress = engine_playback.RenderProgress("done", 3, 3)

    outcome = service.advance(str(row.uuid))

    prefix = f"{row.storage_path}.hls/"
    assert outcome.step is service.Step.STORED
    assert bucket.uploaded == [
        f"{prefix}init.mp4",
        f"{prefix}seg/0.m4s",
        f"{prefix}seg/1.m4s",
        f"{prefix}seg/2.m4s",
        f"{prefix}main.m3u8",
    ]
    db_session.refresh(row)
    assert row.playback_path == f"{prefix}main.m3u8"
    assert row.playback_profile["render"] == {
        "route": "hls_video",
        "max_height": _HEIGHT,
        "audio_stream_index": 1,
        "segments": 3,
    }
    assert row.playback_profile["route"] == "hls_video", "the decision itself is kept"
    assert engine.closed == [str(row.uuid)]


def test_a_file_that_already_has_a_fresh_stored_render_costs_the_engine_nothing(
    db_session, normal_user, engine, bucket, own_session
):
    done = _file(
        db_session,
        normal_user,
        profile=_rendered(),
        playback_path="user_1/x/clip.avi.hls/main.m3u8",
    )

    assert service.advance(str(done.uuid)).step is service.Step.ALREADY
    assert engine.registered == []
    assert bucket.deleted_prefixes == []


@pytest.mark.parametrize(
    "profile",
    [
        pytest.param(_rendered(max_height=1080), id="made-at-another-height"),
        pytest.param(_rendered(route="hls_audio"), id="made-for-another-route"),
        pytest.param(_rendered(track=0), id="made-for-another-track"),
        pytest.param(_HLS_PROFILE, id="made-before-records-existed"),
    ],
)
def test_a_stale_stored_render_is_retired_and_rendered_again(
    profile, db_session, normal_user, engine, bucket, own_session
):
    stale = _file(db_session, normal_user, profile=profile)
    stale.playback_path = storage.playlist_key(str(stale.storage_path))
    db_session.commit()

    outcome = service.advance(str(stale.uuid))

    assert outcome.step is service.Step.PENDING
    assert bucket.deleted_prefixes == [storage.prefix_of(str(stale.storage_path))]
    db_session.refresh(stale)
    assert stale.playback_path is None
    assert "render" not in stale.playback_profile
    ((_sid, spec),) = engine.registered
    assert spec.max_height == _HEIGHT


def test_a_stored_render_of_a_file_that_now_plays_direct_is_retired(
    db_session, normal_user, engine, bucket, own_session
):
    plain = _file(db_session, normal_user, profile={**_DIRECT_PROFILE, "render": {}})
    plain.playback_path = storage.playlist_key(str(plain.storage_path))
    db_session.commit()

    assert service.advance(str(plain.uuid)).step is service.Step.NOT_NEEDED
    assert bucket.deleted_prefixes == [storage.prefix_of(str(plain.storage_path))]
    assert engine.registered == []


def test_a_file_the_browser_plays_as_it_is_needs_no_render(
    db_session, normal_user, engine, bucket, own_session
):
    plain = _file(db_session, normal_user, profile=_DIRECT_PROFILE)

    assert service.advance(str(plain.uuid)).step is service.Step.NOT_NEEDED
    assert engine.registered == []


def test_a_quarantined_file_is_not_rendered(row, db_session, engine, bucket, own_session):
    row.is_quarantined = True
    db_session.commit()

    assert service.advance(str(row.uuid)).step is service.Step.GONE
    assert engine.registered == []


def test_a_file_removed_while_its_render_is_stored_leaves_no_objects(
    row, db_session, engine, bucket, own_session
):
    engine.progress = engine_playback.RenderProgress("done", 3, 3)

    def _delete_the_file(key: str) -> None:
        if key.endswith("main.m3u8"):
            row.is_quarantined = True
            db_session.commit()

    bucket.on_upload = _delete_the_file

    assert service.advance(str(row.uuid)).step is service.Step.GONE
    assert bucket.deleted_prefixes == [f"{row.storage_path}.hls/"]
    db_session.refresh(row)
    assert row.playback_path is None


def test_a_render_of_a_file_taken_down_while_the_engine_rendered_is_never_uploaded(
    row, db_session, engine, bucket, own_session, monkeypatch
):
    def _done_after_a_takedown(_sid):
        row.is_quarantined = True
        db_session.commit()
        return engine_playback.RenderProgress("done", 3, 3)

    monkeypatch.setattr(engine_playback, "render_progress", _done_after_a_takedown)

    assert service.advance(str(row.uuid)).step is service.Step.GONE
    assert bucket.uploaded == []


def test_a_takedown_landing_just_before_the_link_is_not_linked(
    row, db_session, engine, bucket, own_session, monkeypatch
):
    """The quarantine tags the objects the row names: a link made after it would stay untagged."""
    engine.progress = engine_playback.RenderProgress("done", 3, 3)
    link = queries.set_pre_render_path

    def _taken_down_first(db, file_id, path, record):
        row.is_quarantined = True
        db_session.commit()
        return link(db, file_id, path, record)

    monkeypatch.setattr(queries, "set_pre_render_path", _taken_down_first)

    assert service.advance(str(row.uuid)).step is service.Step.GONE
    assert bucket.deleted_prefixes == [f"{row.storage_path}.hls/"]
    db_session.refresh(row)
    assert row.playback_path is None
    assert "render" not in row.playback_profile


@pytest.mark.parametrize("taken_down", [True, False])
def test_a_render_another_run_linked_first_is_kept_only_while_the_file_is_available(
    taken_down, row, db_session, engine, bucket, own_session
):
    engine.progress = engine_playback.RenderProgress("done", 3, 3)

    def _another_run_links(key: str) -> None:
        if key.endswith("main.m3u8"):
            row.playback_path = key
            row.is_quarantined = taken_down
            db_session.commit()

    bucket.on_upload = _another_run_links

    outcome = service.advance(str(row.uuid))

    db_session.refresh(row)
    if taken_down:
        # This run's uploads replaced the objects the takedown tagged: none may survive.
        assert outcome.step is service.Step.GONE
        assert bucket.deleted_prefixes == [f"{row.storage_path}.hls/"]
        assert row.playback_path is None
    else:
        assert outcome.step is service.Step.STORED
        assert bucket.deleted_prefixes == []
        assert row.playback_path == f"{row.storage_path}.hls/main.m3u8"


def test_a_busy_engine_and_a_failed_render_are_not_stored(
    row, engine, bucket, own_session, db_session
):
    engine.busy = True
    assert service.advance(str(row.uuid)).step is service.Step.PENDING

    engine.busy = False
    engine.progress = engine_playback.RenderProgress("failed")
    assert service.advance(str(row.uuid)).step is service.Step.FAILED
    assert bucket.uploaded == []
    db_session.refresh(row)
    assert row.playback_path is None


# ------------------------------------------------------------------------------------ the task


class _Retrying:
    """The bound task: records ``retry`` and raises, as Celery's does under a worker."""

    def __init__(self) -> None:
        self.retries: list[dict] = []

    def retry(self, **kwargs):
        self.retries.append(kwargs)
        raise Retry()


def _run_task(file_uuid: str, monkeypatch: pytest.MonkeyPatch) -> _Retrying:
    bound = _Retrying()
    monkeypatch.setattr(tasks.pre_render_playback, "retry", bound.retry)
    with pytest.raises(Retry):
        tasks.pre_render_playback.run(file_uuid)
    return bound


def test_the_task_retries_instead_of_waiting_while_the_engine_renders(
    row, engine, bucket, own_session, monkeypatch
):
    bound = _run_task(str(row.uuid), monkeypatch)

    assert [r["countdown"] for r in bound.retries] == [
        playback_constants.PLAYBACK_PRE_RENDER_POLL_SECONDS
    ]
    assert tasks.pre_render_playback.max_retries == playback_constants.PLAYBACK_PRE_RENDER_MAX_POLLS


def test_the_task_retries_when_the_engine_is_unreachable(
    row, engine, bucket, own_session, monkeypatch
):
    def _down(_sid):
        raise engine_playback.PlaybackUnavailableError("engine playback unreachable")

    monkeypatch.setattr(engine_playback, "render_progress", _down)

    bound = _run_task(str(row.uuid), monkeypatch)

    assert isinstance(bound.retries[0]["exc"], engine_playback.PlaybackUnavailableError)


def test_the_task_reports_a_stored_render(row, engine, bucket, own_session, monkeypatch):
    engine.progress = engine_playback.RenderProgress("done", 3, 3)
    monkeypatch.setattr(tasks.pre_render_playback, "retry", _Retrying().retry)

    assert tasks.pre_render_playback.run(str(row.uuid)) == {
        "status": "stored",
        "segments": 3,
    }


# ------------------------------------------------------------------------------- the backfill


def test_the_backfill_queues_only_files_without_a_render_for_the_current_settings(
    db_session, normal_user, own_session, sent
):
    system_settings_service.set_setting(
        db_session, playback_settings.KEY_STORAGE_MODE, "pre_render"
    )
    needs = _file(db_session, normal_user)
    _file(db_session, normal_user, profile=_DIRECT_PROFILE)
    _file(
        db_session,
        normal_user,
        profile=_rendered(),
        playback_path="user_1/x/clip.avi.hls/main.m3u8",
    )
    stale = _file(
        db_session,
        normal_user,
        profile=_rendered(max_height=1080),
        playback_path="user_1/y/clip.avi.hls/main.m3u8",
    )
    _file(db_session, normal_user, profile=None)

    # From just before this test's first file: the backfill pages the whole instance by id, and a
    # shared stack's database holds files of its own that would be counted too.
    result = tasks.backfill_pre_render_playback.run(batch_size=100, after_id=needs.id - 1)

    # The browser-playable and the fresh file are visited and skipped; the one without a profile
    # is not visited; the one rendered at another height is rendered again.
    assert result == {"found": 4, "queued": 2}
    assert [(name, args) for name, args, _ in sent] == [
        (service.RENDER_TASK, (str(needs.uuid),)),
        (service.RENDER_TASK, (str(stale.uuid),)),
    ]


def test_the_backfill_pages_by_id_cursor_and_chains_a_full_batch(
    db_session, normal_user, own_session, sent, monkeypatch
):
    system_settings_service.set_setting(
        db_session, playback_settings.KEY_STORAGE_MODE, "pre_render"
    )
    first = _file(db_session, normal_user)
    second = _file(db_session, normal_user)
    chained: list[dict] = []
    monkeypatch.setattr(
        tasks.backfill_pre_render_playback,
        "apply_async",
        lambda **kwargs: chained.append(kwargs["kwargs"]),
    )

    tasks.backfill_pre_render_playback.run(batch_size=2, after_id=first.id - 1)

    assert chained == [{"batch_size": 2, "after_id": second.id}]


def test_the_backfill_does_nothing_in_on_demand_mode(db_session, normal_user, own_session, sent):
    _file(db_session, normal_user)

    assert tasks.backfill_pre_render_playback.run() == {"found": 0, "queued": 0}
    assert sent == []


def test_a_new_file_is_queued_only_when_the_mode_is_pre_render(row, db_session, own_session, sent):
    service.queue_pre_render_if_enabled(row.id)
    assert sent == []

    system_settings_service.set_setting(
        db_session, playback_settings.KEY_STORAGE_MODE, "pre_render"
    )
    service.queue_pre_render_if_enabled(row.id)

    ((name, args, kwargs),) = sent
    assert (name, args) == (service.RENDER_TASK, (str(row.uuid),))
    assert kwargs["retry"] is False


# --------------------------------------------------------------------------------- the endpoint

_BACKFILL_URL = "/api/admin/playback/pre-render"


def test_the_admin_backfill_needs_the_pre_render_mode(client, admin_token_headers, sent):
    response = client.post(_BACKFILL_URL, headers=admin_token_headers)

    assert response.status_code == 409
    assert sent == []


@pytest.mark.parametrize(
    ("change", "queued"),
    [
        ({"max_height": 1080}, True),
        ({"video_transcode": "off"}, True),
        ({"video_encoder": "auto"}, False),
        ({"max_height": _HEIGHT}, False),
    ],
)
def test_a_change_that_makes_stored_renders_stale_queues_their_re_render(
    change, queued, client, admin_token_headers, sent
):
    client.put(
        "/api/admin/settings/playback",
        json={"storage_mode": "pre_render"},
        headers=admin_token_headers,
    )
    sent.clear()

    response = client.put("/api/admin/settings/playback", json=change, headers=admin_token_headers)

    assert response.status_code == 200
    assert [name for name, _, _ in sent] == ([service.BACKFILL_TASK] if queued else [])


def test_a_height_change_in_on_demand_mode_queues_nothing(client, admin_token_headers, sent):
    response = client.put(
        "/api/admin/settings/playback", json={"max_height": 1080}, headers=admin_token_headers
    )

    assert response.status_code == 200
    assert sent == []


def test_the_admin_backfill_queues_one_pass(client, admin_token_headers, sent):
    client.put(
        "/api/admin/settings/playback",
        json={"storage_mode": "pre_render"},
        headers=admin_token_headers,
    )

    response = client.post(_BACKFILL_URL, headers=admin_token_headers)

    assert response.status_code == 202
    assert response.json() == {"status": "queued"}
    assert [name for name, _, _ in sent] == [service.BACKFILL_TASK]


def test_a_plain_user_cannot_start_the_backfill(client, user_token_headers, sent):
    assert client.post(_BACKFILL_URL, headers=user_token_headers).status_code == 403
    assert sent == []
