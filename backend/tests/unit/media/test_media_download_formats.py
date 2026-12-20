"""yt-dlp format selection: each quality maps to its height cap, unknown values fall back to best."""

from __future__ import annotations

import logging

import pytest

from app.services.media_sources import media_download_formats as fmts

BEST_VIDEO = fmts._build_yt_dlp_format_string("best")
BEST_AUDIO = "bestaudio[ext=m4a]/bestaudio/best"


def _stream(height: int, vcodec: str = "avc1.640028") -> dict:
    return {"height": height, "vcodec": vcodec}


@pytest.mark.parametrize(("quality", "height"), list(fmts._QUALITY_HEIGHT_MAP.items()))
def test_each_video_quality_caps_the_height_in_every_video_clause(quality, height):
    spec = fmts._build_yt_dlp_format_string(quality)

    assert spec.count(f"[height<={height}]") == 4
    assert spec.endswith("best[ext=mp4]/best")


def test_best_video_prefers_h264_mp4_and_has_no_height_cap():
    assert "height" not in BEST_VIDEO
    assert BEST_VIDEO.startswith("bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[ext=m4a]")


def test_audio_only_uses_the_bitrate_cap_unless_best():
    assert fmts._build_yt_dlp_format_string(audio_only=True) == BEST_AUDIO
    capped = fmts._build_yt_dlp_format_string(audio_only=True, audio_quality="192")
    assert capped.startswith("bestaudio[abr<=192][ext=m4a]/")


def test_unknown_qualities_fall_back_to_best_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        video = fmts._build_yt_dlp_format_string("8k")
        audio = fmts._build_yt_dlp_format_string(audio_only=True, audio_quality="1")

    assert video == BEST_VIDEO and audio == BEST_AUDIO
    assert "Unknown video_quality '8k'" in caplog.text
    assert "Unknown audio_quality '1'" in caplog.text


def test_the_requested_height_is_used_when_the_source_offers_it():
    spec, text = fmts._select_quality_from_available_formats(
        [_stream(1080), _stream(720)], "1080p", False, "best"
    )

    assert text == "1080p" and "[height<=1080]" in spec


def test_it_steps_down_to_the_highest_height_at_or_below_the_request(caplog):
    with caplog.at_level(logging.INFO):
        spec, text = fmts._select_quality_from_available_formats(
            [_stream(2160), _stream(480), _stream(360)], "1080p", False, "best"
        )

    assert text == "480p" and "[height<=480]" in spec
    assert "stepping down to 480p" in caplog.text


def test_when_only_higher_heights_exist_the_lowest_is_used_and_said_so():
    spec, text = fmts._select_quality_from_available_formats(
        [_stream(1080), _stream(720)], "360p", False, "best"
    )

    assert "[height<=720]" in spec
    assert text.startswith("720p") and "360p was unavailable" in text


def test_audio_only_streams_do_not_count_as_video_heights():
    spec, text = fmts._select_quality_from_available_formats(
        [_stream(1080, vcodec="none"), _stream(480)], "1080p", False, "best"
    )

    assert text == "480p"


def test_no_formats_or_best_choose_the_default_spec():
    assert fmts._select_quality_from_available_formats([], "720p", False, "best") == (
        BEST_VIDEO,
        "best available quality",
    )
    assert (
        fmts._select_quality_from_available_formats([_stream(720)], "best", False, "best")[0]
        == BEST_VIDEO
    )


def test_no_height_metadata_falls_back_to_the_built_string():
    spec, _text = fmts._select_quality_from_available_formats(
        [{"vcodec": "avc1"}], "720p", False, "best"
    )

    assert spec == fmts._build_yt_dlp_format_string("720p")


def test_an_unknown_preference_with_formats_uses_best_available():
    _spec, text = fmts._select_quality_from_available_formats([_stream(720)], "8k", False, "best")

    assert text == "best available quality (unknown preference)"


def test_audio_only_selection_describes_the_bitrate():
    spec, text = fmts._select_quality_from_available_formats([], "best", True, "128")

    assert text == "audio up to 128 kbps" and "abr<=128" in spec


def test_base_options_bound_every_network_wait():
    assert fmts.YT_DLP_BASE_OPTS["socket_timeout"] == 30
    assert fmts.YT_DLP_BASE_OPTS["retries"] == 5
