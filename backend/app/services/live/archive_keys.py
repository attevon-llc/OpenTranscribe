"""Where the engine writes a live session's archive, and where the API assembles it.

Two roots (``engine/crates/ot-engine-live/src/persist.rs`` holds the Rust twin; both are pinned to
``engine/crates/ot-engine-live/tests/fixtures/archive_keys_golden.json``):

* ``live-parts/<file_uuid>/<first_sample, 12 digits>.s16le``: raw s16le mono segments at
  ``core.pipeline_constants.SAMPLE_RATE``, the engine's only write (``PutObject``). The key is the
  segment's position in session time, so a listing is already in time order.
* ``live/<file_uuid>/audio.flac``: the assembled recording (lossless FLAC); the file's
  ``storage_path``. ``audio.wav`` in the same prefix is a recording written before FLAC (the
  legacy multipart upload, or an earlier assembly) and stays valid.
* ``live-parts/<file_uuid>/assembled.wav``: the assembly's work file, the WAV the engine encodes
  to FLAC. It lives with the parts, is not a segment, and goes with them.

A dependency-free module so the recovery code and the erasure receipt name the same keys.
"""

from __future__ import annotations

import re
from typing import Final

ARCHIVE_ROOT = "live"
PARTS_ROOT = "live-parts"
SEGMENT_EXTENSION: Final = ".s16le"
SEGMENT_DIGITS: Final = 12

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_SEGMENT_KEY = re.compile(
    rf"^{PARTS_ROOT}/(?P<file_uuid>{_UUID})/(?P<first_sample>\d{{{SEGMENT_DIGITS}}})"
    rf"{re.escape(SEGMENT_EXTENSION)}$"
)


def archive_prefix(file_uuid: str) -> str:
    """The assembled object's prefix (it also holds a legacy multipart upload's parts)."""
    return f"{ARCHIVE_ROOT}/{file_uuid}/"


def archive_key(file_uuid: str) -> str:
    """The assembled archive object itself (lossless FLAC)."""
    return f"{archive_prefix(file_uuid)}audio.flac"


def wav_archive_key(file_uuid: str) -> str:
    """A recording written as WAV: the legacy multipart upload, or an assembly before FLAC."""
    return f"{archive_prefix(file_uuid)}audio.wav"


def is_archive_key(file_uuid: str, key: str) -> bool:
    """Whether ``key`` is the engine's own recording of this file, in either format."""
    return key in (archive_key(file_uuid), wav_archive_key(file_uuid))


def work_key(file_uuid: str) -> str:
    """The WAV the assembly writes from the parts and encodes to FLAC (deleted with the parts)."""
    return f"{parts_prefix(file_uuid)}assembled.wav"


def parts_prefix(file_uuid: str) -> str:
    """Every segment the engine wrote for one file."""
    return f"{PARTS_ROOT}/{file_uuid}/"


def segment_key(file_uuid: str, first_sample: int) -> str:
    """The segment whose first sample is ``first_sample`` (16 kHz session time)."""
    if not 0 <= first_sample < 10**SEGMENT_DIGITS:
        raise ValueError(f"first_sample out of range: {first_sample}")
    return f"{parts_prefix(file_uuid)}{first_sample:0{SEGMENT_DIGITS}d}{SEGMENT_EXTENSION}"


def parse_segment_key(key: str) -> tuple[str, int] | None:
    """``(file_uuid, first_sample)`` of a segment key, or None for anything else (never trusted)."""
    match = _SEGMENT_KEY.match(key)
    if match is None:
        return None
    return match["file_uuid"], int(match["first_sample"])


def archive_prefixes(file_uuid: str) -> tuple[str, str]:
    """Both roots a file's archive can occupy: ``(parts, assembled)``."""
    return parts_prefix(file_uuid), archive_prefix(file_uuid)
