"""Temporary preprocessed audio: staged on the shared scratch volume, else in the media bucket."""

from __future__ import annotations

import logging
from pathlib import Path

from app.core.config import settings
from app.services.storage import client as storage_client
from app.services.storage import objects as storage_objects
from app.services.storage.errors import STORAGE_UNAVAILABLE_ERRORS

TEMP_PREPROCESS_PREFIX = "temp/preprocess"


def temp_audio_object_name(file_uuid: str) -> str:
    """MinIO object key for the preprocessed WAV."""
    return f"{TEMP_PREPROCESS_PREFIX}/{file_uuid}/audio.wav"


def upload_temp_audio(file_uuid: str, local_path: str) -> str:
    """Stage the preprocessed audio.wav for consumption by downstream workers.

    Phase 2 PR #4: when the shared scratch volume is available we move the
    WAV into ``/scratch/opentranscribe/{file_uuid}/audio.wav`` (one atomic
    rename, zero network I/O) and skip the MinIO round-trip entirely.
    Multi-host deployments without the scratch mount fall through to the
    original MinIO upload path, preserving backward compatibility.
    """
    _logger = logging.getLogger(__name__)
    from app.utils import scratch_volume

    # Scratch-first fast path
    if scratch_volume.is_scratch_available():
        file_size = Path(local_path).stat().st_size
        dest = scratch_volume.write_audio(file_uuid, local_path)
        if dest is not None:
            _logger.info(f"Staged temp audio ({file_size / (1024 * 1024):.1f}MB) to scratch {dest}")
            return str(dest)
        _logger.warning("scratch write failed; falling back to MinIO temp upload")

    # Fallback: MinIO temp bucket (cross-host compatible). Use tuned part
    # size so multi-hundred-MB WAVs transfer in ~64 MiB chunks rather than
    # the minio-py 5 MB default.
    object_name = temp_audio_object_name(file_uuid)
    file_size = Path(local_path).stat().st_size
    with Path(local_path).open("rb") as f:
        storage_client.minio_client.put_object(
            settings.MEDIA_BUCKET_NAME,
            object_name,
            f,
            file_size,
            content_type="audio/wav",
            part_size=storage_objects.PRESIGNED_PUT_PART_SIZE
            if file_size >= storage_objects.PRESIGNED_PUT_PART_SIZE
            else 0,
        )
    _logger.info(f"Uploaded temp audio ({file_size / (1024 * 1024):.1f}MB) to {object_name}")
    return object_name


def download_temp_audio(file_uuid: str, local_path: str) -> None:
    """Fetch the preprocessed audio.wav for a downstream worker.

    Tries the shared scratch volume first (same-host hard-link path), then
    falls back to MinIO temp when the scratch copy isn't present. Raises
    the underlying MinIO exception when neither source has the file.
    """
    from app.utils import scratch_volume

    if scratch_volume.read_audio(file_uuid, local_path):
        return

    object_name = temp_audio_object_name(file_uuid)
    storage_client.minio_client.fget_object(settings.MEDIA_BUCKET_NAME, object_name, local_path)


def cleanup_temp_audio(file_uuid: str) -> None:
    """Remove preprocessed audio from both scratch and MinIO temp (best-effort)."""
    _logger = logging.getLogger(__name__)
    from app.utils import scratch_volume

    # Scratch dir — best effort, shared volume may not be mounted
    scratch_volume.cleanup(file_uuid)

    # MinIO temp — always try; no-op if nothing there
    object_name = temp_audio_object_name(file_uuid)
    try:
        storage_client.minio_client.remove_object(settings.MEDIA_BUCKET_NAME, object_name)
        _logger.info(f"Cleaned up temp audio: {object_name}")
    except STORAGE_UNAVAILABLE_ERRORS as e:
        _logger.warning(f"Temp audio cleanup failed (non-fatal): {e}", exc_info=True)
