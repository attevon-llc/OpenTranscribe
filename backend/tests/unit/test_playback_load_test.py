"""``scripts/bench/playback-load-test.py``: the L-1 gate arithmetic and the playlist reader.

The run itself needs a stack, a GPU and the host lock, so it is a wave run. What gates the plan's
numbers is pure and is tested here: a wrong percentile or a gate that cannot fail would turn L-1
into a rubber stamp.
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from collections.abc import Mapping
from pathlib import Path

import pytest
import requests
from requests.adapters import BaseAdapter

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "bench" / "playback-load-test.py"
_spec = importlib.util.spec_from_file_location("playback_load_test", _SCRIPT)
assert _spec is not None and _spec.loader is not None
load = importlib.util.module_from_spec(_spec)
sys.modules["playback_load_test"] = load
_spec.loader.exec_module(load)

PLAYLIST = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-TARGETDURATION:6
#EXT-X-PLAYLIST-TYPE:VOD
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MEDIA-SEQUENCE:0
#EXT-X-MAP:URI="init.mp4"
#EXTINF:6.000,
seg/0.m4s
#EXTINF:6.000,
seg/1.m4s
#EXTINF:2.500,
seg/2.m4s
#EXT-X-ENDLIST
"""


def viewer(waits: list[float] | None = None, *, refused: bool = False, error: str | None = None):
    return load.ViewerResult(
        admitted=not refused and error is None,
        refused_busy=refused,
        error=error,
        waits_s=waits or [],
    )


class TestPercentile:
    def test_interpolates_between_ranks(self) -> None:
        assert load.percentile([1.0, 2.0, 3.0, 4.0], 0.5) == pytest.approx(2.5)
        assert load.percentile([1.0, 2.0, 3.0, 4.0, 5.0], 0.95) == pytest.approx(4.8)

    def test_edges_and_empty(self) -> None:
        assert load.percentile([7.0], 0.95) == 7.0
        assert load.percentile([3.0, 1.0], 0.0) == 1.0
        assert load.percentile([], 0.95) == 0.0


class TestParsePlaylist:
    def test_reads_every_segment_with_its_own_duration(self) -> None:
        assert load.parse_playlist(PLAYLIST) == [
            ("seg/0.m4s", 6.0),
            ("seg/1.m4s", 6.0),
            ("seg/2.m4s", 2.5),
        ]

    def test_ignores_tags_and_blank_lines(self) -> None:
        assert load.parse_playlist("#EXTM3U\n\n#EXT-X-ENDLIST\n") == []


def test_slowdown_is_relative_to_the_run_alone() -> None:
    assert load.slowdown_pct(100.0, 108.0) == pytest.approx(8.0)
    assert load.slowdown_pct(100.0, 95.0) == pytest.approx(-5.0)


class TestGate:
    limits = load.Thresholds(max_slowdown_pct=10.0, max_p95_s=6.0, max_sessions=2)

    def test_passes_when_the_transcription_barely_slows_and_segments_arrive(self) -> None:
        views = [viewer([0.4, 0.9, 1.1]), viewer([0.5, 0.7])]
        assert load.evaluate_gate(views, 100.0, 108.0, self.limits) == []

    def test_fails_when_the_transcription_slows_more_than_ten_percent(self) -> None:
        failures = load.evaluate_gate([viewer([0.5])], 100.0, 110.5, self.limits)
        assert len(failures) == 1 and "slowed 10.5%" in failures[0]

    def test_fails_on_a_slow_p95_at_the_session_cap(self) -> None:
        views = [viewer([1.0] * 18 + [8.0, 9.0]), viewer([1.0])]
        failures = load.evaluate_gate(views, 100.0, 100.0, self.limits)
        assert len(failures) == 1 and "p95 segment wait" in failures[0]

    def test_a_viewer_error_fails_the_run(self) -> None:
        failures = load.evaluate_gate(
            [viewer([0.5]), viewer(error="HTTPError: 500")], 100.0, 100.0, self.limits
        )
        assert any("HTTPError: 500" in failure for failure in failures)

    def test_over_the_cap_the_extra_viewers_must_be_refused(self) -> None:
        refused = [viewer([0.5]), viewer([0.5]), viewer(refused=True)]
        assert load.evaluate_gate(refused, 100.0, 100.0, self.limits) == []
        admitted = [viewer([0.5]), viewer([0.5]), viewer([0.5])]
        failures = load.evaluate_gate(admitted, 100.0, 100.0, self.limits)
        assert failures == ["0 refusal(s), expected at least 1"]

    def test_p95_is_not_gated_over_the_cap_but_refusals_below_it_fail(self) -> None:
        slow = [viewer([20.0]), viewer([20.0]), viewer(refused=True)]
        assert load.evaluate_gate(slow, 100.0, 100.0, self.limits) == []
        below = [viewer([0.5]), viewer(refused=True)]
        failures = load.evaluate_gate(below, 100.0, 100.0, self.limits)
        assert failures == ["1 refusal(s) at or below max_sessions"]


class TestCommandLine:
    def test_help_documents_the_run_and_exits_zero(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exit_info:
            load.parse_args(["--help"])
        assert exit_info.value.code == 0
        assert "--sessions" in capsys.readouterr().out

    def test_requires_existing_files(self, tmp_path: Path) -> None:
        with pytest.raises(SystemExit) as exit_info:
            load.parse_args(
                ["--sessions", "2", "--video", str(tmp_path / "nope.avi"), "--transcribe-file", "x"]
            )
        assert exit_info.value.code == 2

    def test_accepts_real_files(self, tmp_path: Path) -> None:
        video, speech = tmp_path / "v.avi", tmp_path / "s.wav"
        video.write_bytes(b"x")
        speech.write_bytes(b"x")
        options = load.parse_args(
            ["--sessions", "3", "--video", str(video), "--transcribe-file", str(speech)]
        )
        assert (options.sessions, options.max_sessions, options.seek_every) == (3, 2, 8)


class _Capture(BaseAdapter):
    """Records the request the session would put on the wire; answers like ``POST /api/files``."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[requests.PreparedRequest] = []

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: float | tuple[float | None, float | None] | None = None,
        verify: bool | str = True,
        cert: str | tuple[str, str] | None = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        self.sent.append(request)
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"uuid": "11111111-1111-1111-1111-111111111111"}'
        response.request = request
        return response

    def close(self) -> None:
        return None


class TestUpload:
    def test_the_file_part_declares_its_mime_type(self, tmp_path: Path) -> None:
        # The first run of L-1 exited "not measured": POST /api/files answered 400 to a part with
        # no Content-Type, which requests omits for a bare (name, handle) tuple.
        video = tmp_path / "load_long.avi"
        video.write_bytes(b"RIFF....AVI ")
        capture = _Capture()
        stack = load.Stack.__new__(load.Stack)
        stack.base = "http://stack.test"
        stack.http = requests.Session()
        stack.http.mount("http://", capture)

        assert stack.upload(video) == "11111111-1111-1111-1111-111111111111"

        (request,) = capture.sent
        assert isinstance(request.body, bytes)
        assert b"Content-Type: video/x-msvideo" in request.body


class _Scripted(BaseAdapter):
    """Answers each URL path from a queue of (status, headers, body); records the paths asked."""

    def __init__(self, script: dict[str, list[tuple[int, dict[str, str], bytes]]]) -> None:
        super().__init__()
        self.script = script
        self.asked: list[str] = []

    def send(
        self,
        request: requests.PreparedRequest,
        stream: bool = False,
        timeout: float | tuple[float | None, float | None] | None = None,
        verify: bool | str = True,
        cert: str | tuple[str, str] | None = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        path = (request.url or "").split("stack.test", 1)[1]
        self.asked.append(path)
        status, headers, body = self.script[path].pop(0)
        response = requests.Response()
        response.status_code = status
        response.headers.update(headers)
        response._content = body
        response.request = request
        return response

    def close(self) -> None:
        return None


class TestViewerRetriesWhileTheEnginePrepares:
    def test_a_503_on_init_mp4_is_retried_by_retry_after_as_hls_js_does(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A transcode route answers 503 + Retry-After on the playlist AND on init.mp4 until the
        # first fragment exists; the viewer failed on the first 503 for init.mp4 and so could
        # not measure a transcode at all.
        busy = (503, {"Retry-After": "0"}, b"")
        adapter = _Scripted(
            {
                "/api/files/f1/playback-session": [(200, {}, b'{"url": "/play/f1/index.m3u8"}')],
                "/play/f1/index.m3u8": [busy, (200, {}, PLAYLIST.encode())],
                "/play/f1/init.mp4": [busy, busy, (200, {}, b"init")],
            }
        )
        stack = load.Stack.__new__(load.Stack)
        stack.base = "http://stack.test"
        stack.http = requests.Session()
        stack.http.headers["Authorization"] = "Bearer t"
        stop = threading.Event()
        stop.set()  # the playback loop is not under test; only the start-up is
        original = requests.Session
        monkeypatch.setattr(load.requests, "Session", lambda: _mounted(original(), adapter))
        result = load.run_viewer(stack, "f1", seek_every=8, stop=stop, seed=1)

        assert result.error is None, result.error
        assert result.admitted
        assert adapter.asked.count("/play/f1/init.mp4") == 3


def _mounted(session: requests.Session, adapter: BaseAdapter) -> requests.Session:
    session.mount("http://", adapter)
    return session
