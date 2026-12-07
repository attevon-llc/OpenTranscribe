"""Issue #661 E2 phase 2.6 — rediarize_task must reuse the scratch-volume WAV directly
(no copy, no cleanup of the shared namespace) when it's available.
"""

from __future__ import annotations

from app.tasks import rediarize_task
from app.utils import scratch_volume


def test_prepare_audio_returns_scratch_path_with_no_cleanup_dir(tmp_path, monkeypatch):
    scratch_root = tmp_path / "scratch"
    scratch_root.mkdir()
    monkeypatch.setattr(scratch_volume, "SCRATCH_DIR", scratch_root)
    monkeypatch.setattr(scratch_volume, "_scratch_is_shared", lambda: True)

    file_uuid = "44444444-4444-4444-4444-444444444444"
    src = tmp_path / "src.wav"
    src.write_bytes(b"RIFF....WAVEfmt ")
    scratch_dest = scratch_volume.write_audio(file_uuid, str(src))
    assert scratch_dest is not None

    audio_path, temp_dir = rediarize_task._prepare_audio(
        storage_path="s3://irrelevant",
        content_type="audio/wav",
        filename="irrelevant.wav",
        file_uuid=file_uuid,
    )

    assert audio_path == str(scratch_dest)
    assert temp_dir is None, "must not return a dir the caller would rmtree the scratch ns with"
