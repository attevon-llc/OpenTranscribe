"""The HLS playback routes: session open, the authorising proxy, and what concealment answers.

DEFECT THIS CATCHES: a viewer-facing URL that outlives the file or its access. Every failure that
could reveal whether a file exists must answer the same 404, a deleted, trashed or quarantined
file must stop playing before its token expires, and an engine that forgot the session (restart)
must not surface as a broken player. The engine is faked at the HTTP boundary with
``httpx.MockTransport`` (httpx docs, "Mock transports"); Postgres is the real savepoint session.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import json
import time
import uuid
from collections.abc import Callable

import httpx
import pytest
from fastapi import status

from app.engine_client import playback as engine_playback
from app.models.media import MediaFile
from app.services.playback import decision
from app.services.playback import delivery
from app.services.playback import session_service
from app.services.playback import tokens

pytestmark = pytest.mark.unit

_PROFILE_VIDEO = {
    "v": 1,
    "route": "hls_video",
    "route_no_video": "hls_audio",
    "mime": None,
    "vcodec": "mpeg4",
    "acodec": "mp3",
    "duration": 60.0,
}
_PROFILE_COPY = {
    "v": 1,
    "route": "hls_copy",
    "route_no_video": "hls_copy",
    "mime": None,
    "copy_mime": 'video/mp4; codecs="avc1.64001F, mp4a.40.2"',
    "vcodec": "h264",
    "acodec": "ac3",
    "duration": 60.0,
}
_PROFILE_AUDIO = {
    "v": 1,
    "route": "hls_audio",
    "route_no_video": "hls_audio",
    "mime": None,
    "vcodec": None,
    "acodec": "pcm_s16be",
    "duration": 30.0,
}
_PROFILE_DIRECT = {
    "v": 1,
    "route": "direct",
    "route_no_video": "direct",
    "mime": 'video/mp4; codecs="avc1.64001F, mp4a.40.2"',
    "vcodec": "h264",
    "acodec": "aac",
    "duration": 60.0,
}
_NOT_FOUND = {"detail": "Not found"}


class FakeEngine:
    """The engine's playback HTTP surface, recorded."""

    def __init__(self) -> None:
        self.registered: dict[str, dict] = {}
        self.requests: list[httpx.Request] = []
        self.busy = False
        self.forget_sessions = False
        self.purged: list[str] = []
        self.status_for: Callable[[str], int] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        parts = request.url.path.removeprefix("/v1/playback/").split("/")
        if request.method == "PUT":
            if self.busy:
                return httpx.Response(503, json={"code": "playback_busy"})
            self.registered[parts[1]] = json.loads(request.content)
            self.forget_sessions = False
            return httpx.Response(202, json={"state": "preparing"})
        if request.method == "DELETE":
            self.purged.append(parts[1])
            return httpx.Response(204)
        if parts[1] not in self.registered or self.forget_sessions:
            return httpx.Response(404)
        wanted = "/".join(parts[2:])
        if self.status_for and self.status_for(wanted) != 200:
            return httpx.Response(self.status_for(wanted))
        body = b"#EXTM3U\n" if wanted == "main.m3u8" else b"0123456789"
        if "range" in request.headers:
            return httpx.Response(
                206,
                stream=httpx.ByteStream(body[2:6]),
                headers={"Content-Range": "bytes 2-5/10", "Accept-Ranges": "bytes"},
            )
        return httpx.Response(
            200,
            stream=httpx.ByteStream(body),
            headers={"Content-Type": "video/mp4", "Accept-Ranges": "bytes"},
        )


@pytest.fixture
def engine(monkeypatch, db_session) -> FakeEngine:
    fake = FakeEngine()
    monkeypatch.setattr(engine_playback, "playback_available", lambda: True)
    monkeypatch.setattr(
        engine_playback, "engine_auth_headers", lambda: {"Authorization": "Bearer test-secret"}
    )
    monkeypatch.setattr(
        engine_playback,
        "_control_client",
        lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)),
    )
    monkeypatch.setattr(
        engine_playback,
        "_async_client",
        httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)),
    )

    @contextlib.contextmanager
    def _scope():
        yield db_session

    monkeypatch.setattr(session_service, "session_scope", _scope)
    monkeypatch.setattr(
        session_service, "get_internal_presigned_url", lambda key, **_k: f"http://minio/{key}"
    )
    monkeypatch.setattr(
        delivery, "get_file_url", lambda key, **_k: f"https://storage.test/{key}?sig=x"
    )
    monkeypatch.setenv("SKIP_S3", "False")
    return fake


def _file(db, owner, profile, **fields) -> MediaFile:
    file_uuid = uuid.uuid4()
    row = MediaFile(
        uuid=file_uuid,
        filename="clip.avi",
        title="clip",
        storage_path=f"user_{owner.id}/{file_uuid.hex}/clip.avi",
        content_type="video/x-msvideo",
        file_size=10,
        status="completed",
        is_public=False,
        user_id=owner.id,
        playback_profile=profile,
        **fields,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _open(client, headers, row, reason="server_route"):
    return client.post(
        f"/api/files/{row.uuid}/playback-session", json={"reason": reason}, headers=headers
    )


def _token_of(url: str) -> str:
    return url.split("/hls/")[1].split("/")[0]


def _base(url: str) -> str:
    return url.rsplit("/", 1)[0]


# --------------------------------------------------------------------------- opening a session


def test_a_transcoded_file_gets_an_hls_url_and_registers_with_the_engine(
    client, user_token_headers, normal_user, db_session, engine
):
    row = _file(db_session, normal_user, _PROFILE_VIDEO)

    response = _open(client, user_token_headers, row)

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert body["delivery"] == "hls"
    assert body["playback"] == "transcoded"
    assert body["url"].startswith(f"/api/files/{row.uuid}/hls/")
    assert body["url"].endswith("/main.m3u8")
    (session_id, spec), *_ = engine.registered.items()
    assert spec["route"] == "hls_video"
    assert spec["max_height"] == 720
    assert spec["video_encoder"] == "auto"
    assert spec["source_url"] == f"http://minio/{row.storage_path}"
    verified = tokens.verify(_token_of(body["url"]))
    assert verified is not None and verified.session_id == session_id
    assert engine.requests[0].headers["authorization"] == "Bearer test-secret"


def test_a_copied_file_streams_hls_and_names_the_type_the_client_must_decode(
    client, user_token_headers, normal_user, db_session, engine
):
    row = _file(db_session, normal_user, _PROFILE_COPY)

    body = _open(client, user_token_headers, row).json()

    assert body["delivery"] == "hls"
    assert body["playback"] == "remuxed"
    assert body["mime"] == _PROFILE_COPY["copy_mime"]
    assert list(engine.registered.values())[-1]["route"] == "hls_copy"


@pytest.mark.parametrize("reason", ["client_codec", "media_error"])
def test_a_client_that_cannot_decode_the_copied_picture_gets_the_transcode(
    client, user_token_headers, normal_user, db_session, engine, reason
):
    row = _file(db_session, normal_user, _PROFILE_COPY)

    body = _open(client, user_token_headers, row, reason=reason).json()

    assert body["playback"] == "transcoded"
    assert body["mime"] is None
    assert list(engine.registered.values())[-1]["route"] == "hls_video"


def test_an_expired_copy_session_is_reopened_as_a_copy(
    client, user_token_headers, normal_user, db_session, engine
):
    row = _file(db_session, normal_user, _PROFILE_COPY)

    body = _open(client, user_token_headers, row, reason="expired").json()

    assert body["playback"] == "remuxed"
    assert list(engine.registered.values())[-1]["route"] == "hls_copy"


def test_a_client_that_cannot_decode_a_copy_with_transcoding_off_gets_the_sound_only(
    client, user_token_headers, normal_user, db_session, engine
):
    from app.services.playback import settings as playback_settings

    playback_settings.update_settings(db_session, video_transcode="off")
    db_session.commit()
    row = _file(db_session, normal_user, _PROFILE_COPY)

    body = _open(client, user_token_headers, row, reason="client_codec").json()

    assert body["playback"] == "audio_only"
    assert list(engine.registered.values())[-1]["route"] == "hls_audio"


def test_an_audio_original_gets_a_converted_stream_and_a_video_with_transcoding_off_audio_only(
    client, user_token_headers, normal_user, db_session, engine
):
    audio = _file(db_session, normal_user, _PROFILE_AUDIO)
    assert _open(client, user_token_headers, audio).json()["playback"] == "converted"

    from app.services.playback import settings as playback_settings

    playback_settings.update_settings(db_session, video_transcode="off")
    db_session.commit()
    video = _file(db_session, normal_user, _PROFILE_VIDEO)
    body = _open(client, user_token_headers, video).json()
    assert body["playback"] == "audio_only"
    assert list(engine.registered.values())[-1]["route"] == "hls_audio"


def test_a_direct_file_is_served_as_itself_without_touching_the_engine(
    client, user_token_headers, normal_user, db_session, engine
):
    row = _file(db_session, normal_user, _PROFILE_DIRECT)

    body = _open(client, user_token_headers, row).json()

    assert (body["delivery"], body["playback"]) == ("progressive", "original")
    assert body["mime"] == _PROFILE_DIRECT["mime"]
    assert body["url"].startswith("https://storage.test/")
    assert engine.requests == []


@pytest.mark.parametrize("reason", ["client_codec", "media_error", "expired"])
def test_a_client_that_cannot_play_the_original_is_demoted_to_hls(
    client, user_token_headers, normal_user, db_session, engine, reason
):
    row = _file(db_session, normal_user, _PROFILE_DIRECT)

    body = _open(client, user_token_headers, row, reason).json()

    assert (body["delivery"], body["playback"]) == ("hls", "transcoded")


def test_a_file_without_a_profile_is_probed_and_stored_when_the_client_asks_for_hls(
    client, user_token_headers, normal_user, db_session, engine, fake_media_engine, monkeypatch
):
    from app.engine_client._gen import engine_pb2 as pb

    row = _file(db_session, normal_user, None)
    monkeypatch.setattr(delivery, "get_internal_presigned_url", lambda key, **_k: f"http://m/{key}")
    fake_media_engine.probe_reply = pb.ProbeResponse(
        format_name="avi",
        duration_s=12.0,
        streams=[
            pb.MediaStream(kind=pb.MEDIA_STREAM_KIND_VIDEO, codec="mpeg4"),
            pb.MediaStream(kind=pb.MEDIA_STREAM_KIND_AUDIO, codec="mp3"),
        ],
    )

    body = _open(client, user_token_headers, row, "media_error").json()

    assert body["delivery"] == "hls"
    db_session.refresh(row)
    assert row.playback_profile is not None
    assert row.playback_profile["route"] == "hls_video"
    (request,) = fake_media_engine.requests
    assert request.source.presigned_url == f"http://m/{row.storage_path}"


def test_an_engine_without_playback_leaves_the_original_marked_unavailable(
    client, user_token_headers, normal_user, db_session, engine, monkeypatch
):
    monkeypatch.setattr(engine_playback, "playback_available", lambda: False)
    row = _file(db_session, normal_user, _PROFILE_VIDEO)

    body = _open(client, user_token_headers, row).json()

    assert (body["delivery"], body["playback"]) == ("progressive", "unavailable")
    assert body["url"].startswith("https://storage.test/")
    assert engine.requests == []


def test_a_busy_engine_is_a_503_with_retry_after_and_a_code(
    client, user_token_headers, normal_user, db_session, engine
):
    engine.busy = True
    row = _file(db_session, normal_user, _PROFILE_VIDEO)

    response = _open(client, user_token_headers, row)

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.headers["retry-after"] == "2"
    assert response.json()["detail"]["code"] == "playback_busy"


def test_opening_a_session_is_audited_as_media_access(
    client, user_token_headers, normal_user, db_session, engine, monkeypatch
):
    from app.api.endpoints.files import playback as endpoint

    seen: list[dict] = []

    def _record(*_args, **kwargs) -> bool:
        seen.append(kwargs)
        return True

    monkeypatch.setattr(endpoint, "record_file_event", _record)
    row = _file(db_session, normal_user, _PROFILE_VIDEO)

    _open(client, user_token_headers, row, "client_codec")

    assert [e["details"] for e in seen] == [{"kind": "playback_session", "reason": "client_codec"}]
    assert seen[0]["file"].uuid == row.uuid


def test_a_stranger_cannot_open_a_session_and_learns_nothing(
    client, other_user_auth_headers, normal_user, db_session, engine
):
    row = _file(db_session, normal_user, _PROFILE_VIDEO)
    missing = client.post(
        f"/api/files/{uuid.uuid4()}/playback-session",
        json={"reason": "server_route"},
        headers=other_user_auth_headers,
    )

    denied = _open(client, other_user_auth_headers, row)

    assert denied.status_code == missing.status_code == status.HTTP_404_NOT_FOUND
    assert denied.json() == missing.json()
    assert engine.registered == {}


# --------------------------------------------------------------------------- the proxy


@pytest.fixture
def playing(client, user_token_headers, normal_user, db_session, engine):
    """An open session: (file row, base URL up to the token)."""
    row = _file(db_session, normal_user, _PROFILE_VIDEO)
    url = _open(client, user_token_headers, row).json()["url"]
    return row, _base(url)


def test_the_playlist_init_and_segments_stream_through_with_the_authorisation_hidden(
    client, playing, engine
):
    row, base = playing

    playlist = client.get(f"{base}/main.m3u8")
    segment = client.get(f"{base}/seg/3.m4s")

    assert playlist.status_code == segment.status_code == 200
    assert playlist.content == b"#EXTM3U\n"
    assert segment.content == b"0123456789"
    assert segment.headers["cache-control"] == "private, max-age=3600"
    assert "authorization" not in segment.headers
    forwarded = [r for r in engine.requests if r.method == "GET"]
    assert all(r.headers["authorization"] == "Bearer test-secret" for r in forwarded)


def test_leaving_the_page_releases_the_engine_slot_and_the_session_registers_again_on_return(
    client, playing, engine
):
    row, base = playing
    session_id = next(iter(engine.registered))

    released = client.post(f"{base}/release")

    assert released.status_code == 204
    assert engine.purged == [session_id]
    # The engine forgot it; the next request from a page that came back registers it from the token.
    engine.registered.clear()
    assert client.get(f"{base}/main.m3u8").status_code == 200
    assert session_id in engine.registered


def test_a_range_request_is_passed_through_and_answered_206(client, playing, engine):
    _row, base = playing

    response = client.get(f"{base}/seg/0.m4s", headers={"Range": "bytes=2-5"})

    assert response.status_code == status.HTTP_206_PARTIAL_CONTENT
    assert response.content == b"2345"
    assert response.headers["content-range"] == "bytes 2-5/10"
    assert engine.requests[-1].headers["range"] == "bytes=2-5"


def test_a_malformed_range_is_not_forwarded(client, playing, engine):
    _row, base = playing

    response = client.get(f"{base}/seg/0.m4s", headers={"Range": "bytes=0-1,5-9; x"})

    assert response.status_code == 200
    assert "range" not in engine.requests[-1].headers


def _break(db, row, how):
    if how == "trashed":
        row.deleted_at = datetime.datetime.now(datetime.UTC)
        row.purge_after = row.deleted_at + datetime.timedelta(days=30)
        row.deleted_by_user_id = row.user_id
        row.trash_origin = "user"
    elif how == "quarantined":
        row.is_quarantined = True
    elif how == "deleted":
        db.delete(row)
    db.commit()


@pytest.mark.parametrize("how", ["trashed", "quarantined", "deleted"])
def test_a_file_that_stops_being_available_stops_playing_with_the_same_404(
    client, playing, db_session, how
):
    row, base = playing
    unknown = client.get(f"{base.rsplit('/hls/', 1)[0]}/hls/garbage/main.m3u8")
    assert client.get(f"{base}/main.m3u8").status_code == 200

    _break(db_session, row, how)

    for path in ("main.m3u8", "init.mp4", "seg/0.m4s"):
        response = client.get(f"{base}/{path}")
        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json() == _NOT_FOUND == unknown.json()


def test_a_transferred_or_moved_file_stops_playing(client, playing, db_session, other_user):
    row, base = playing
    row.user_id = other_user.id
    db_session.commit()

    assert client.get(f"{base}/main.m3u8").json() == _NOT_FOUND


def test_every_bad_token_answers_the_same_404(client, playing, db_session, normal_user):
    row, base = playing
    prefix = base.rsplit("/hls/", 1)[0]
    good = tokens.verify(_token_of(base + "/x"))
    assert good is not None
    other_file = _file(db_session, normal_user, _PROFILE_VIDEO)

    def issue(**kw):
        return tokens.issue(dataclasses.replace(good, **kw))

    bad = {
        "garbage": "not-a-token",
        "empty-ish": "x.y",
        "expired": issue(expires_at=int(time.time()) - 5),
        "other-file": issue(file_uuid=str(other_file.uuid)),
        "other-org": issue(org_id=99),
        "other-owner": issue(owner_id=good.owner_id + 1),
    }
    for name, token in bad.items():
        url = f"/api/files/{row.uuid}/hls/{token}/main.m3u8"
        response = client.get(url)
        assert response.status_code == 404, name
        assert response.json() == _NOT_FOUND, name
    assert client.get(
        f"/api/files/{uuid.uuid4()}/hls/{base.rsplit('/', 1)[1]}/main.m3u8"
    ).json() == (_NOT_FOUND)
    assert client.get("/api/files/not-a-uuid/hls/x/main.m3u8").json() == _NOT_FOUND
    del prefix


@pytest.mark.parametrize("number", ["60", "9999", "99999999999", "-1", "x", "1.5", "٣"])
def test_a_segment_out_of_range_or_malformed_is_a_404_and_never_reaches_the_engine(
    client, playing, engine, number
):
    _row, base = playing
    before = len(engine.requests)

    response = client.get(f"{base}/seg/{number}.m4s")

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json() == _NOT_FOUND
    assert len(engine.requests) == before


def test_the_last_valid_segment_is_forwarded(client, playing):
    _row, base = playing
    assert client.get(f"{base}/seg/0.m4s").status_code == 200
    # 60 s at 6 s = 10 segments, plus one of slack.
    assert client.get(f"{base}/seg/10.m4s").status_code == 200


def test_an_engine_that_forgot_the_session_is_registered_again_once(client, playing, engine):
    _row, base = playing
    engine.registered.clear()
    engine.forget_sessions = True

    response = client.get(f"{base}/seg/2.m4s")

    assert response.status_code == 200
    assert len(engine.registered) == 1
    puts = [r for r in engine.requests if r.method == "PUT"]
    assert len(puts) == 2


def test_an_engine_that_still_has_no_session_after_reregistering_is_a_404(
    client, playing, engine, monkeypatch
):
    _row, base = playing
    monkeypatch.setattr(
        engine,
        "handle",
        lambda r: httpx.Response(202) if r.method == "PUT" else httpx.Response(404),
    )
    monkeypatch.setattr(
        engine_playback,
        "_async_client",
        httpx.AsyncClient(transport=httpx.MockTransport(engine.handle)),
    )
    monkeypatch.setattr(
        engine_playback,
        "_control_client",
        lambda: httpx.Client(transport=httpx.MockTransport(engine.handle)),
    )

    assert client.get(f"{base}/init.mp4").json() == _NOT_FOUND


def test_a_preparing_or_failing_engine_is_a_retryable_503(client, playing, engine):
    _row, base = playing
    engine.status_for = lambda path: 503 if path == "main.m3u8" else 500

    preparing = client.get(f"{base}/main.m3u8")
    failing = client.get(f"{base}/seg/0.m4s")

    for response in (preparing, failing):
        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.headers["retry-after"] == "2"
    assert preparing.json()["detail"]["code"] == "playback_preparing"
    assert failing.json()["detail"]["code"] == "playback_unavailable"


def test_a_busy_engine_on_reregistration_is_playback_busy(client, playing, engine):
    _row, base = playing
    engine.forget_sessions = True
    engine.busy = True

    response = client.get(f"{base}/main.m3u8")

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json()["detail"]["code"] == "playback_busy"


def test_playback_urls_carry_cors_headers_for_an_allowed_origin(client, playing):
    from app.core.config import settings

    _row, base = playing
    origin = settings.CORS_ORIGINS[0]

    response = client.get(f"{base}/main.m3u8", headers={"Origin": origin})

    assert response.headers["access-control-allow-origin"] == origin


# ---------------------------------------------------------------- a stored pre-render plays from storage


class FakeBucket:
    """The stored render's objects, read through ``minio_service`` as the proxy reads them."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.reads: list[tuple[str, int, int]] = []

    def size(self, key: str) -> int | None:
        data = self.objects.get(key)
        return None if data is None else len(data)

    def stream(self, key: str, *, offset: int = 0, length: int = 0):
        self.reads.append((key, offset, length))
        if key not in self.objects:
            raise FileNotFoundError(key)
        return iter([self.objects[key][offset : offset + length]])


@pytest.fixture
def bucket(monkeypatch) -> FakeBucket:
    import app.services.storage.objects as objects_minio_service

    fake = FakeBucket()
    monkeypatch.setattr(objects_minio_service, "object_exists_and_size", fake.size)
    monkeypatch.setattr(objects_minio_service, "open_object_stream", fake.stream)
    return fake


def _source_of(url: str) -> str:
    token = tokens.verify(_token_of(url))
    assert token is not None, url
    return token.source


def _stored(db, owner, bucket, profile, *, route, max_height=720, segments=3):
    from app.services.playback import pre_render_storage

    record = pre_render_storage.render_record(
        decision.PlaybackRoute(route), max_height, None, segments
    )
    row = _file(db, owner, {**profile, "render": record})
    prefix = pre_render_storage.prefix_of(str(row.storage_path))
    row.playback_path = pre_render_storage.playlist_key(str(row.storage_path))
    db.commit()
    bucket.objects = {
        f"{prefix}main.m3u8": b'#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n',
        f"{prefix}init.mp4": b"init-bytes",
        **{f"{prefix}seg/{n}.m4s": f"segment-{n}-bytes".encode() for n in range(segments)},
    }
    return row, prefix


def test_a_fresh_stored_render_plays_from_storage_and_the_engine_is_never_asked(
    client, user_token_headers, normal_user, db_session, engine, bucket
):
    row, prefix = _stored(db_session, normal_user, bucket, _PROFILE_VIDEO, route="hls_video")

    body = _open(client, user_token_headers, row).json()
    base = _base(body["url"])
    playlist = client.get(body["url"])
    segment = client.get(f"{base}/seg/1.m4s")

    assert (body["delivery"], body["playback"]) == ("hls", "transcoded")
    assert _source_of(body["url"]) == tokens.SOURCE_STORED
    assert playlist.status_code == status.HTTP_200_OK
    assert playlist.content.startswith(b"#EXTM3U")
    assert playlist.headers["content-type"] == "application/vnd.apple.mpegurl"
    assert segment.content == b"segment-1-bytes"
    assert segment.headers["cache-control"] == "private, max-age=3600"
    assert engine.registered == {} and engine.requests == []
    assert [key for key, _, _ in bucket.reads] == [f"{prefix}main.m3u8", f"{prefix}seg/1.m4s"]


def test_a_stored_render_plays_while_the_engine_is_down(
    client, user_token_headers, normal_user, db_session, engine, bucket, monkeypatch
):
    monkeypatch.setattr(engine_playback, "playback_available", lambda: False)
    row, _ = _stored(db_session, normal_user, bucket, _PROFILE_COPY, route="hls_copy")

    body = _open(client, user_token_headers, row).json()

    assert (body["delivery"], body["playback"]) == ("hls", "remuxed")
    assert client.get(body["url"]).status_code == status.HTTP_200_OK


def test_a_range_of_a_stored_segment_is_answered_206(
    client, user_token_headers, normal_user, db_session, engine, bucket
):
    row, prefix = _stored(db_session, normal_user, bucket, _PROFILE_VIDEO, route="hls_video")
    base = _base(_open(client, user_token_headers, row).json()["url"])

    response = client.get(f"{base}/seg/0.m4s", headers={"Range": "bytes=2-5"})

    assert response.status_code == status.HTTP_206_PARTIAL_CONTENT
    assert response.content == b"gmen"
    assert response.headers["content-range"] == "bytes 2-5/15"
    assert bucket.reads[-1] == (f"{prefix}seg/0.m4s", 2, 4)


def test_a_segment_past_the_stored_count_and_a_retired_render_are_the_uniform_404(
    client, user_token_headers, normal_user, db_session, engine, bucket
):
    row, _ = _stored(db_session, normal_user, bucket, _PROFILE_VIDEO, route="hls_video")
    base = _base(_open(client, user_token_headers, row).json()["url"])

    past = client.get(f"{base}/seg/3.m4s")
    bucket.objects = {}
    retired = client.get(f"{base}/main.m3u8")

    assert past.status_code == retired.status_code == status.HTTP_404_NOT_FOUND
    assert past.json() == retired.json() == _NOT_FOUND


def test_a_render_made_at_another_height_is_stale_and_the_engine_transcodes(
    client, user_token_headers, normal_user, db_session, engine, bucket
):
    """DEFECT: an admin's new ``max_height`` kept serving renders made at the old one."""
    row, _ = _stored(
        db_session, normal_user, bucket, _PROFILE_VIDEO, route="hls_video", max_height=1080
    )

    body = _open(client, user_token_headers, row).json()

    assert _source_of(body["url"]) == tokens.SOURCE_ENGINE
    ((_sid, spec),) = engine.registered.items()
    assert spec["max_height"] == 720
    assert bucket.reads == []


def test_a_height_change_does_not_stale_a_render_with_no_picture_to_scale(
    client, user_token_headers, normal_user, db_session, engine, bucket
):
    """CONTROL: an audio rendition (and a copied picture) has no height to be stale about."""
    row, _ = _stored(
        db_session, normal_user, bucket, _PROFILE_AUDIO, route="hls_audio", max_height=1080
    )

    body = _open(client, user_token_headers, row).json()

    assert _source_of(body["url"]) == tokens.SOURCE_STORED
    assert engine.registered == {}


def test_a_client_that_cannot_decode_the_copied_picture_never_gets_the_stored_copy(
    client, user_token_headers, normal_user, db_session, engine, bucket
):
    """The transcode it asks for is another route than the stored copy rendition."""
    row, _ = _stored(db_session, normal_user, bucket, _PROFILE_COPY, route="hls_copy")

    body = _open(client, user_token_headers, row, "client_codec").json()

    assert body["playback"] == "transcoded"
    assert _source_of(body["url"]) == tokens.SOURCE_ENGINE
