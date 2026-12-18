"""Every ingest fetch is bounded by the tenant's byte ceiling while the bytes arrive (U-10).

Before: watch-source downloads, MediaCMS streams and thumbnail fetches had no byte cap, the
watch ingest trusted the LISTING size, and yt-dlp used a hardcoded 15 GB instead of the
tenant limit. Each test below feeds a source that is larger than the ceiling and asserts the
transfer stops.
"""

from __future__ import annotations

import io
import sys
import types
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from requests.adapters import HTTPAdapter
from requests.structures import CaseInsensitiveDict

from app.services.media_sources import media_download_service as mds
from app.services.media_sources import media_download_ytdlp as ytdlp
from app.services.media_sources.media_download_thumbnails import _download_media_thumbnail_sync
from app.services.media_sources.protected_media_plugins import mediacms
from app.services.media_sources.protected_media_types import MediaRequest
from app.services.watch_sources import processing
from app.services.watch_sources.base import RemoteFileInfo
from app.services.watch_sources.s3_client import S3WatchClient
from app.services.watch_sources.smb_client import SMBWatchClient
from app.utils.bounded_transfer import TransferBudget
from app.utils.bounded_transfer import TransferLimitError
from tests.fixtures.helpers import make_stub_module
from tests.fixtures.helpers import stub_public_dns


def test_smb_download_stops_at_the_ceiling(monkeypatch, tmp_path):
    payload = b"x" * 5000
    fake = make_stub_module(
        "smbclient",
        open_file=lambda path, mode="rb", **kw: io.BytesIO(payload),
        stat=lambda path: types.SimpleNamespace(st_size=len(payload), st_mtime=0),
        register_session=lambda *a, **k: None,
        ClientConfig=lambda *a, **k: None,
    )
    monkeypatch.setitem(sys.modules, "smbclient", fake)
    client = SMBWatchClient(server="s", share="sh", path="/", username="u", password="p")
    client._registered = True
    dest = tmp_path / "clip.mp4"

    with pytest.raises(TransferLimitError):
        client.download_file("\\\\s\\sh\\clip.mp4", str(dest), max_bytes=1000)

    assert not dest.exists() or dest.stat().st_size <= 1000


def test_s3_download_over_the_ceiling_never_starts(monkeypatch, tmp_path):
    boto = MagicMock()
    boto.head_object.return_value = {"ContentLength": 5000}
    client = S3WatchClient(endpoint_url=None, bucket="b")
    monkeypatch.setattr(client, "_client", lambda: boto)

    with pytest.raises(TransferLimitError):
        client.download_file("key.mp4", str(tmp_path / "k.mp4"), max_bytes=1000)

    boto.download_file.assert_not_called()


def test_the_watch_import_hands_the_tenant_ceiling_to_the_download(monkeypatch):
    seen: dict[str, Any] = {}
    client = MagicMock()
    client.download_file.side_effect = lambda path, dest, max_bytes=None: (
        seen.update(max_bytes=max_bytes) or 0
    )
    monkeypatch.setattr(processing, "_claim_import", lambda *_a: (1, "smb", False, 1000))
    monkeypatch.setattr(processing, "_record_error", lambda *a: None)

    info = RemoteFileInfo(path="a.mp4", name="a.mp4", size=500, modified_time=None)
    assert processing.import_single_file(9, info, client) == "error"

    assert seen["max_bytes"] == 1000


def test_the_watch_import_refuses_a_listing_over_the_ceiling_before_downloading(monkeypatch):
    client = MagicMock()
    skipped: list[tuple[int, str]] = []
    monkeypatch.setattr(processing, "_claim_import", lambda *_a: (1, "smb", False, 1000))
    monkeypatch.setattr(processing, "_record_too_large", lambda *a: skipped.append(a))

    info = RemoteFileInfo(path="a.mp4", name="a.mp4", size=5000, modified_time=None)
    assert processing.import_single_file(9, info, client) == "skipped_invalid"

    client.download_file.assert_not_called()
    assert skipped == [(9, "a.mp4")]


def _body(size: int) -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    response._content = b"x" * size
    response._content_consumed = True
    return response


def test_a_mediacms_stream_stops_at_the_ceiling(tmp_path):
    with pytest.raises(TransferLimitError):
        mediacms.MediacmsProvider._write_stream(
            _body(1200), str(tmp_path / "m.mp4"), 0, None, TransferBudget(1000)
        )


def test_a_mediacms_stream_with_a_declared_size_over_the_ceiling_writes_nothing(tmp_path):
    path = tmp_path / "m.mp4"

    with pytest.raises(TransferLimitError):
        mediacms.MediacmsProvider._write_stream(
            _body(1200), str(path), 5000, None, TransferBudget(1000)
        )

    assert not path.exists()


def test_an_oversized_thumbnail_is_dropped_not_buffered(monkeypatch):
    stub_public_dns(monkeypatch, domain="thumbs.example.com")
    uploads: list[bytes] = []
    monkeypatch.setattr(
        "app.services.media_sources.media_download_thumbnails.upload_file",
        lambda **kw: uploads.append(kw["file_content"].read()),
    )

    def fake_send(self, request, *a, **k):
        resp = requests.Response()
        resp.status_code = 200
        resp.headers = CaseInsensitiveDict({})
        resp._content = b"x" * (6 * 1024 * 1024)
        resp._content_consumed = True
        resp.url = request.url or ""
        resp.request = request
        return resp

    monkeypatch.setattr(HTTPAdapter, "send", fake_send)

    result = _download_media_thumbnail_sync(
        {"thumbnail": "https://thumbs.example.com/t.jpg"}, user_id=1, media_file_id=7
    )

    assert result is None
    assert uploads == []


class _FakeYoutubeDL:
    instances: list[_FakeYoutubeDL] = []

    def __init__(self, options):
        self.options = options
        _FakeYoutubeDL.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download):
        return {"title": "Talk", "ext": "mp4", "formats": [], "duration": 60}

    def download(self, urls):
        return None


def test_ytdlp_uses_the_given_ceiling_and_not_a_hardcoded_one(monkeypatch, tmp_path):
    _FakeYoutubeDL.instances = []
    monkeypatch.setattr(ytdlp.yt_dlp, "YoutubeDL", _FakeYoutubeDL)
    monkeypatch.setattr(ytdlp.settings, "TEMP_DIR", tmp_path)
    monkeypatch.setattr(ytdlp.settings, "YOUTUBE_COOKIE_FILE", None)
    monkeypatch.setattr(ytdlp.settings, "YOUTUBE_COOKIE_BROWSER", None)
    (tmp_path / "Talk.mp4").write_bytes(b"x")

    ytdlp.download("https://m.example.com/v", str(tmp_path), max_bytes=1234)

    assert {i.options["max_filesize"] for i in _FakeYoutubeDL.instances} == {1234}


def test_the_download_service_resolves_the_ceiling_from_the_requests_tenant(monkeypatch, tmp_path):
    from app.core.config import settings
    from app.services.organizations import tenant_limits

    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", 10**12)
    monkeypatch.setattr(
        tenant_limits,
        "_upload_limits_resolver",
        lambda org: tenant_limits.TenantUploadLimits(max_file_bytes=4242) if org else None,
    )
    seen: dict[str, Any] = {}
    monkeypatch.setattr(mds.registry, "providers", lambda: ())
    monkeypatch.setattr(
        mds.media_download_ytdlp, "download", lambda *a, **k: seen.update(k) or "done"
    )
    service = mds.MediaDownloadService()
    monkeypatch.setattr(service, "is_valid_media_url", lambda url: True)

    service.download_video(
        MediaRequest("https://m.example.com/v", user_id=1, organization_id=7), str(tmp_path)
    )

    assert seen["max_bytes"] == 4242
