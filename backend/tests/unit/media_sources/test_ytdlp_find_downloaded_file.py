"""The yt-dlp output lookup finds what yt-dlp wrote, whatever it is called (U-18).

The expected name is rebuilt with a regex that differs from yt-dlp's ``restrictfilenames``, and
the fallback only knew four video suffixes, so audio-only (``.m4a``) and non-ASCII titles ended
in ``FileNotFoundError`` for a file that was on disk. The work directory is scanned for a
finished file instead, skipping yt-dlp's in-progress files.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.media_sources.media_download_ytdlp import _find_downloaded_file


def _write(directory: Path, name: str, size: int) -> None:
    (directory / name).write_bytes(b"x" * size)


def test_an_audio_only_download_is_found(tmp_path):
    _write(tmp_path, "Some_Talk.m4a", 10)

    assert Path(_find_downloaded_file(str(tmp_path), "Some Talk", "mp4")).name == "Some_Talk.m4a"


def test_a_non_ascii_title_is_found(tmp_path):
    _write(tmp_path, "ビデオ.mp4", 10)

    assert Path(_find_downloaded_file(str(tmp_path), "____", "mp4")).name == "ビデオ.mp4"


def test_in_progress_and_temp_files_are_never_returned(tmp_path):
    _write(tmp_path, "talk.mp4.part", 500)
    _write(tmp_path, "talk.f137.mp4.ytdl", 500)
    _write(tmp_path, "a.temp.mp4", 500)
    _write(tmp_path, "talk.mp4", 10)

    assert Path(_find_downloaded_file(str(tmp_path), "other", "mp4")).name == "talk.mp4"


def test_the_expected_name_wins_when_it_exists(tmp_path):
    _write(tmp_path, "expected.mp4", 10)
    _write(tmp_path, "bigger.mkv", 500)

    assert Path(_find_downloaded_file(str(tmp_path), "expected", "mp4")).name == "expected.mp4"


def test_only_unfinished_files_is_not_found(tmp_path):
    _write(tmp_path, "talk.mp4.part", 10)

    with pytest.raises(FileNotFoundError):
        _find_downloaded_file(str(tmp_path), "talk", "mp4")
