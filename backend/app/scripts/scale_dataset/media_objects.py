"""Media objects behind built files (plan 7.2 "Media modes").

``rows``  nothing is stored; fast, and a media request 404s (API-only runs that never play media).
``stub``  a one-second silent WAV is stored at every built file's ``storage_path``.
``copy``  a server-side copy of the seed object, so bytes and size are real.

``shared`` (clones pointing at the seed object) is not offered: ``media_file.storage_path`` has a
unique index, so two rows cannot name one object.
"""

from __future__ import annotations

import io
import struct
from concurrent.futures import ThreadPoolExecutor
from typing import Any

MODES = ("rows", "stub", "copy")
WORKERS = 8
STUB_RATE = 8000


def stub_wav(seconds: int = 1) -> bytes:
    """A silent 16-bit mono PCM WAV of ``seconds`` seconds."""
    data = b"\x00\x00" * STUB_RATE * seconds
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
    header += struct.pack("<IHHIIHH", 16, 1, 1, STUB_RATE, STUB_RATE * 2, 2, 16)
    return header + b"data" + struct.pack("<I", len(data)) + data


def materialize(mode: str, records: list[dict[str, Any]]) -> int:
    """Create the objects for ``records`` in ``mode``; returns how many were stored."""
    if mode not in MODES:
        raise ValueError(f"media mode must be one of {MODES}, got {mode!r}")
    if mode == "rows":
        return 0
    from minio.commonconfig import CopySource

    import app.services.storage.client as client_minio_service
    import app.services.storage.objects as objects_minio_service
    from app.core.config import settings

    wav = stub_wav()
    bucket = settings.MEDIA_BUCKET_NAME

    def one(rec: dict[str, Any]) -> None:
        if mode == "stub":
            objects_minio_service.upload_file(
                io.BytesIO(wav), len(wav), rec["storage_path"], "audio/wav"
            )
        else:
            if not rec.get("seed_storage_path"):
                raise ValueError("copy mode needs a seed bundle exported with storage paths")
            client_minio_service.minio_client.copy_object(
                bucket, rec["storage_path"], CopySource(bucket, rec["seed_storage_path"])
            )

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(one, records))
    return len(records)
