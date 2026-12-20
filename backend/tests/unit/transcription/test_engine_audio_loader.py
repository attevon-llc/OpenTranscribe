"""Removal of the engine job's shared-volume WAV: only that file, and a failure never raises."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.engine_client.audio_loader import cleanup_shared_volume_wav


def test_an_existing_wav_is_removed(tmp_path: Path):
    wav = tmp_path / "job.wav"
    wav.write_bytes(b"RIFF")

    cleanup_shared_volume_wav(str(wav))

    assert not wav.exists()


@pytest.mark.parametrize("path", [None, ""])
def test_no_path_is_a_noop(path, tmp_path: Path):
    bystander = tmp_path / "bystander.wav"
    bystander.write_bytes(b"x")

    cleanup_shared_volume_wav(path)

    assert bystander.exists()


def test_a_missing_file_is_a_noop(tmp_path: Path):
    missing = tmp_path / "gone.wav"

    cleanup_shared_volume_wav(str(missing))

    assert not missing.exists()


def test_an_unremovable_file_is_logged_with_its_name_and_not_raised(tmp_path, monkeypatch, caplog):
    import logging

    wav = tmp_path / "locked.wav"
    wav.write_bytes(b"RIFF")

    def refuse(self, *a, **k):
        raise PermissionError("read-only volume")

    monkeypatch.setattr(Path, "unlink", refuse)

    with caplog.at_level(logging.DEBUG, logger="app.engine_client.audio_loader"):
        cleanup_shared_volume_wav(str(wav))

    assert wav.exists()
    assert str(wav) in caplog.text


def test_only_the_named_file_is_removed(tmp_path: Path):
    keep = tmp_path / "other.wav"
    keep.write_bytes(b"x")
    target = tmp_path / "job.wav"
    target.write_bytes(b"x")

    cleanup_shared_volume_wav(str(target))

    assert keep.exists()
