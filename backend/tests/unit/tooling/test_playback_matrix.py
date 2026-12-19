"""The playback format matrix: rows are coherent, and the pinned ffmpeg really makes each one.

DEFECT THIS CATCHES: a matrix row whose file is not what its name claims (an "MPEG-4 AVI" that
is H.264, a "FLAC in MKV" that is AAC) makes the playback tests pass or fail for the wrong
format. Every generated file is re-probed with the pinned ffprobe and must carry the codecs the
row declares. The generation test needs the extracted pinned ffmpeg
(``PLAYBACK_FFMPEG_DIR`` or ``.claude/tmp/ffmpeg-*``), and not the host's: it skips without it,
as ``test_playback_rendition.py`` skips without ffmpeg.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.fixtures import playback_matrix as matrix

try:
    PINNED: matrix.Ffmpeg | None = matrix.pinned_ffmpeg()
except matrix.PinnedFfmpegMissingError:
    PINNED = None

needs_pinned = pytest.mark.skipif(
    PINNED is None, reason="the pinned ffmpeg is not installed (set PLAYBACK_FFMPEG_DIR)"
)


def _duration(path: Path) -> float:
    """Container duration in seconds, by the pinned ffprobe."""
    assert PINNED is not None
    return float(
        subprocess.run(
            [
                str(PINNED.ffprobe),
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
            env=PINNED.env,
        ).stdout
    )


class TestRows:
    def test_names_are_unique_and_keep_their_extension(self) -> None:
        assert len({row.name for row in matrix.ROWS}) == len(matrix.ROWS)
        assert all(Path(row.name).suffix for row in matrix.ROWS)

    def test_committed_rows_point_at_files_that_exist(self) -> None:
        committed = [row for row in matrix.ROWS if row.committed]
        assert {row.name for row in committed} == {"v.webm", "hevc.mp4", "theora.ogv"}
        for row in committed:
            assert (matrix.MEDIA_DIR / str(row.committed)).is_file(), row.name

    def test_every_generated_row_has_an_ffmpeg_command(self) -> None:
        assert [row.name for row in matrix.ROWS if not (row.committed or row.args)] == []

    def test_audio_files_are_never_routed_to_video_transcode(self) -> None:
        audio_only = {row.name: row.route for row in matrix.ROWS if not row.has_picture}
        assert audio_only
        assert set(audio_only.values()) == {"direct", "hls_audio"}

    def test_video_files_never_use_the_audio_only_route_by_default(self) -> None:
        # playback.video_transcode=auto: a video always keeps its picture (plan section 1.1).
        routes = {row.route for row in matrix.ROWS if row.has_picture}
        assert routes == {"direct", "hls_copy", "hls_video"}

    def test_only_hevc_is_demoted_by_the_client_check(self) -> None:
        demoted = {row.name for row in matrix.ROWS if row.chromium_demotes}
        assert demoted == {"hevc.mp4"}
        assert matrix.BY_NAME["hevc.mp4"].route == "direct"

    def test_the_long_rows_are_outside_the_per_format_set(self) -> None:
        names = {row.name for row in matrix.FORMAT_ROWS}
        assert matrix.SEEK_ROW not in names and matrix.LOAD_ROW not in names

    def test_every_issue_1055_format_is_present(self) -> None:
        wanted = {
            "v.avi",
            "v.wmv",
            "v.mpg",
            "v.ts",
            "v.flv",
            "v.3gp",
            "mpeg4.mp4",
            "mpeg4.mkv",
            "theora.ogv",
            "prores.mov",
            "hevc.mp4",
            "ac3.mkv",
            "flac.mkv",
            "mp3.mkv",
            "pcm.mov",
            "alac.mov",
        }
        assert wanted <= set(matrix.BY_NAME)


class TestFfmpegResolution:
    def test_the_environment_variable_wins_and_adds_the_library_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "bin").mkdir()
        (tmp_path / "lib").mkdir()
        (tmp_path / "bin" / "ffmpeg").write_text("")
        monkeypatch.setenv("PLAYBACK_FFMPEG_DIR", str(tmp_path))
        monkeypatch.setenv("LD_LIBRARY_PATH", "/already")
        tool = matrix.pinned_ffmpeg()
        assert tool.ffmpeg == tmp_path / "bin" / "ffmpeg"
        assert tool.env["LD_LIBRARY_PATH"] == f"{tmp_path}/lib:/already"

    def test_a_static_build_without_a_lib_directory_adds_no_library_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "ffmpeg").write_text("")
        monkeypatch.setenv("PLAYBACK_FFMPEG_DIR", str(tmp_path))
        monkeypatch.setenv("LD_LIBRARY_PATH", "/already")
        assert matrix.pinned_ffmpeg().env["LD_LIBRARY_PATH"] == "/already"

    def test_the_host_pin_is_found_without_the_environment_variable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "ffmpeg").write_text("")
        monkeypatch.delenv("PLAYBACK_FFMPEG_DIR", raising=False)
        monkeypatch.setattr(matrix, "_PINNED_DIRS", (str(tmp_path),))
        assert matrix.pinned_ffmpeg().ffmpeg == tmp_path / "bin" / "ffmpeg"

    def test_a_missing_pin_is_an_error_not_a_fallback_to_the_host(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PLAYBACK_FFMPEG_DIR", str(tmp_path / "nowhere"))
        monkeypatch.setattr(matrix, "_PINNED_DIRS", ())
        with pytest.raises(matrix.PinnedFfmpegMissingError, match="not installed"):
            matrix.pinned_ffmpeg()


@needs_pinned
class TestGeneration:
    def test_a_build_without_the_authoring_encoders_is_named_not_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(matrix.Ffmpeg, "encoders", lambda _self: {"libx264", "aac"})
        with pytest.raises(matrix.PinnedFfmpegMissingError, match="mpeg4"):
            matrix.generate_matrix(tmp_path, PINNED)

    @pytest.fixture(scope="class")
    def files(self, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
        return matrix.generate_matrix(tmp_path_factory.mktemp("matrix"), PINNED)

    def test_every_format_row_is_generated(self, files: dict[str, Path]) -> None:
        assert set(files) == {row.name for row in matrix.FORMAT_ROWS}
        assert all(path.stat().st_size > 0 for path in files.values())

    def test_each_file_carries_the_codecs_its_row_declares(self, files: dict[str, Path]) -> None:
        assert PINNED is not None
        wrong = {
            row.name: matrix.probe_codecs(files[row.name], PINNED)
            for row in matrix.FORMAT_ROWS
            if matrix.probe_codecs(files[row.name], PINNED) != (row.vcodec, row.acodec)
        }
        assert wrong == {}

    def test_every_committed_row_carries_the_speech_clip_audio(self, tmp_path: Path) -> None:
        # The committed v.webm once held 0.6 s of a 440 Hz sine, so the pipeline staged 0.0 MB
        # of audio and ended "No speech detected"; the 37 cases of TestFormatMatrix share one
        # upload fixture and all errored. Every row must carry the speech clip's own audio.
        assert PINNED is not None
        clip = _duration(matrix.SPEECH_VIDEO)
        short = {
            row.name: duration
            for row in matrix.ROWS
            if row.committed
            and (duration := _duration(matrix.generate(row, tmp_path, PINNED))) < clip - 0.5
        }
        assert short == {}

    def test_the_seek_row_spans_ten_segments(self, tmp_path: Path) -> None:
        assert PINNED is not None
        path = matrix.generate(matrix.BY_NAME[matrix.SEEK_ROW], tmp_path, PINNED)
        duration = float(
            subprocess.run(
                [
                    str(PINNED.ffprobe),
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=nw=1:nk=1",
                    str(path),
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
                env=PINNED.env,
            ).stdout
        )
        assert 59 <= duration <= 62
