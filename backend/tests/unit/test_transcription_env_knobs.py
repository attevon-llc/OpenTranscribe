"""Transcription, diarization and storage knobs read through ``app.core.env`` keep their
variable name, default and parse rules (the former raw ``os.getenv`` sites)."""

from __future__ import annotations

import pytest

from app.core import env
from app.services import minio_service
from app.services.media_source_resolution import MediaSourceResolver
from app.tasks.transcription.audio_processor import _ffmpeg_threads


def _set(monkeypatch: pytest.MonkeyPatch, name: str, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


@pytest.mark.unit
@pytest.mark.parametrize(("value", "expected"), [(None, 0), ("3", 3), ("0", 0), ("weird", 0)])
def test_ffmpeg_threads(monkeypatch, value, expected):
    _set(monkeypatch, "FFMPEG_THREADS", value)
    assert _ffmpeg_threads() == expected


@pytest.mark.unit
@pytest.mark.parametrize(("value", "divisor"), [(None, 8), ("4", 4), ("junk", 8), ("0", 1)])
def test_ffmpeg_threads_auto_divides_by_cpu_worker_concurrency(monkeypatch, value, divisor):
    from app.tasks.transcription import audio_processor

    monkeypatch.setattr(audio_processor, "effective_cpu_count", lambda: 64)
    _set(monkeypatch, "FFMPEG_THREADS", "auto")
    _set(monkeypatch, "CPU_WORKER_CONCURRENCY", value)
    assert _ffmpeg_threads() == 64 // divisor


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, True), ("true", True), ("FALSE", False), ("0", False), ("no", False), ("off", True)],
)
def test_mediacms_verify_ssl_env_fallback(monkeypatch, value, expected):
    _set(monkeypatch, "MEDIACMS_VERIFY_SSL", value)
    assert MediaSourceResolver.__new__(MediaSourceResolver).verify_ssl is expected


@pytest.mark.unit
def test_ssl_cert_file_overrides_certifi_bundle(monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/custom.pem")
    assert minio_service._ca_bundle_path() == "/etc/ssl/custom.pem"
    monkeypatch.delenv("SSL_CERT_FILE")
    assert minio_service._ca_bundle_path().endswith(".pem")


@pytest.mark.unit
def test_env_raw_keeps_blank_values(monkeypatch):
    monkeypatch.setenv("A7_RAW", " x ")
    assert env.env_raw("A7_RAW") == " x "
    monkeypatch.delenv("A7_RAW")
    assert env.env_raw("A7_RAW") is None
