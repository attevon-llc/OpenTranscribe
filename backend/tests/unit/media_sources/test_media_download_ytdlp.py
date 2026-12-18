"""``media_download_ytdlp``: the options handed to yt-dlp and what is made of its result."""

from __future__ import annotations

import pytest

from app.core.exceptions import InvalidInputError
from app.core.exceptions import OperationFailedError
from app.services.media_sources import media_download_ytdlp as ytdlp
from app.services.media_sources.media_download_formats import DownloadOptions
from app.services.media_sources.protected_media_types import DownloadedMedia

URL = "https://videos.example.com/watch?v=abc"


class _FakeYoutubeDL:
    """Records every option set it is built with and replays a canned metadata record."""

    instances: list[_FakeYoutubeDL] = []
    info: dict = {}

    def __init__(self, options):
        self.options = options
        self.downloaded: list[str] = []
        _FakeYoutubeDL.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download):
        return _FakeYoutubeDL.info

    def download(self, urls):
        self.downloaded.extend(urls)


@pytest.fixture
def fake_ydl(monkeypatch, tmp_path):
    _FakeYoutubeDL.instances = []
    _FakeYoutubeDL.info = {"title": "Talk", "ext": "mp4", "formats": [], "duration": 60}
    monkeypatch.setattr(ytdlp.yt_dlp, "YoutubeDL", _FakeYoutubeDL)
    monkeypatch.setattr(ytdlp.settings, "TEMP_DIR", tmp_path)
    monkeypatch.setattr(ytdlp.settings, "YOUTUBE_COOKIE_FILE", None)
    monkeypatch.setattr(ytdlp.settings, "YOUTUBE_COOKIE_BROWSER", None)
    return _FakeYoutubeDL


def _write(tmp_path, name="Talk.mp4"):
    (tmp_path / name).write_bytes(b"x")
    return str(tmp_path / name)


def test_a_download_returns_the_file_it_found_with_its_metadata(fake_ydl, tmp_path):
    path = _write(tmp_path)

    result = ytdlp.download(URL, str(tmp_path))

    assert result == DownloadedMedia(file_path=path, filename="Talk.mp4", info=fake_ydl.info)
    assert fake_ydl.instances[-1].downloaded == [URL]


def test_video_options_remux_to_mp4_and_stay_within_the_size_limit(fake_ydl, tmp_path):
    _write(tmp_path)

    ytdlp.download(URL, str(tmp_path), max_bytes=15 * 1024**3)

    options = fake_ydl.instances[-1].options
    assert options["merge_output_format"] == "mp4"
    assert options["max_filesize"] == 15 * 1024**3
    assert options["no_playlist"] is True
    assert [p["key"] for p in options["postprocessors"]] == ["FFmpegVideoRemuxer", "FFmpegMetadata"]
    assert options["outtmpl"] == str(tmp_path / "%(title)s.%(ext)s")


def test_audio_only_extracts_m4a(fake_ydl, tmp_path):
    _write(tmp_path, "Talk.m4a")
    fake_ydl.info = {**fake_ydl.info, "ext": "m4a"}

    ytdlp.download(URL, str(tmp_path), quality=DownloadOptions(audio_only=True))

    options = fake_ydl.instances[-1].options
    assert options["merge_output_format"] == "m4a"
    assert options["postprocessors"] == [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}]


def test_media_over_four_hours_is_fetched_as_audio_only(fake_ydl, tmp_path):
    _write(tmp_path, "Talk.m4a")
    fake_ydl.info = {**fake_ydl.info, "duration": 4 * 3600 + 1, "ext": "m4a"}

    ytdlp.download(URL, str(tmp_path))

    options = fake_ydl.instances[-1].options
    assert options["format"] == "bestaudio[ext=m4a]/bestaudio"
    assert options["merge_output_format"] == "m4a"


def test_exactly_four_hours_keeps_the_video(fake_ydl, tmp_path):
    _write(tmp_path)
    fake_ydl.info = {**fake_ydl.info, "duration": 4 * 3600}

    ytdlp.download(URL, str(tmp_path))

    assert fake_ydl.instances[-1].options["merge_output_format"] == "mp4"


def test_progress_is_mapped_onto_the_twenty_to_sixty_band(fake_ydl, tmp_path):
    _write(tmp_path)
    seen: list[tuple[int, str]] = []

    ytdlp.download(URL, str(tmp_path), progress_callback=lambda p, m: seen.append((p, m)))

    hook = fake_ydl.instances[-1].options["progress_hooks"][0]
    hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100})
    hook({"status": "downloading", "downloaded_bytes": 500, "total_bytes": 100})
    hook({"status": "downloading", "downloaded_bytes": 10})
    hook({"status": "finished", "downloaded_bytes": 100, "total_bytes": 100})
    assert seen == [(40, "Downloading video..."), (60, "Downloading video...")]


def test_no_progress_hook_without_a_callback(fake_ydl, tmp_path):
    _write(tmp_path)

    ytdlp.download(URL, str(tmp_path))

    assert "progress_hooks" not in fake_ydl.instances[-1].options


def test_a_cookie_file_is_passed_when_it_exists(fake_ydl, tmp_path, monkeypatch):
    _write(tmp_path)
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# jar")
    monkeypatch.setattr(ytdlp.settings, "YOUTUBE_COOKIE_FILE", str(cookies))
    monkeypatch.setattr(ytdlp.settings, "YOUTUBE_COOKIE_BROWSER", "firefox")

    ytdlp.download(URL, str(tmp_path))

    options = fake_ydl.instances[-1].options
    assert options["cookiefile"] == str(cookies)
    assert "cookiesfrombrowser" not in options


def test_browser_cookies_are_used_when_there_is_no_cookie_file(fake_ydl, tmp_path, monkeypatch):
    _write(tmp_path)
    monkeypatch.setattr(ytdlp.settings, "YOUTUBE_COOKIE_BROWSER", "firefox")

    ytdlp.download(URL, str(tmp_path))

    assert fake_ydl.instances[-1].options["cookiesfrombrowser"] == ("firefox", None, None, None)


def test_a_renamed_output_is_still_found(fake_ydl, tmp_path):
    path = _write(tmp_path, "something else.webm")

    assert ytdlp.download(URL, str(tmp_path)).file_path == path


def test_a_download_that_wrote_nothing_is_an_operation_failure(fake_ydl, tmp_path):
    with pytest.raises(OperationFailedError):
        ytdlp.download(URL, str(tmp_path))


def test_a_yt_dlp_download_error_is_a_fixed_400(monkeypatch, fake_ydl, tmp_path):
    def _boom(self, urls):
        raise ytdlp.yt_dlp.DownloadError("ERROR: cookie file /secret/path rejected")

    monkeypatch.setattr(_FakeYoutubeDL, "download", _boom)

    with pytest.raises(InvalidInputError) as exc:
        ytdlp.download(URL, str(tmp_path))

    assert exc.value.detail == "The media could not be downloaded from that URL."
    assert "/secret/path" not in str(exc.value)


def test_read_info_returns_the_metadata_record(fake_ydl):
    assert ytdlp.read_info(URL) is fake_ydl.info


def test_read_info_refuses_a_non_record(fake_ydl, monkeypatch):
    fake_ydl.info = {}
    monkeypatch.setattr(_FakeYoutubeDL, "extract_info", lambda self, url, download: None)

    with pytest.raises(InvalidInputError):
        ytdlp.read_info(URL)
