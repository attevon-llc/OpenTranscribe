"""Assemble a live session's segments into ``live/<file_uuid>/audio.flac`` (issue #69).

The engine writes raw s16le segments under ``live-parts/<file_uuid>/`` (``archive_keys.py``: the
key is the segment's position in session time). After the session this module lists them, lays
them out in time order with exact silence in every hole, writes the WAV header with the TRUE
lengths and streams header, segments and silence into one work object beside the parts. The same
shape as Amazon Chime SDK's concatenation pipeline over its 5-second capture chunks and LiveKit
Egress's segment output: short immutable chunks while recording, one file assembled afterwards.

The recording is that work file as lossless FLAC (about 43 % of the PCM size on meeting speech,
``docs/results/benchmarks/v080/live-archive-flac-ratio.md``). Python never encodes: the engine's
``MediaService.Render`` audio export reads the work file through a presigned URL and streams the
FLAC back, which is stored. ``Render`` takes one source, not a list of parts, which is why the
work file exists. The SHA-256 the engine reports is over the PCM, so it is checked on the PCM
streamed into the work file, before encoding.

Memory is bounded: segment bodies are read in :data:`READ_CHUNK` pieces and minio-py uploads the
stream of unknown length as a multipart upload holding one :data:`PART_SIZE` part at a time; the
FLAC goes through a temporary file, never memory. (minio-py ``put_object`` with ``length=-1`` and
``part_size``, ``fput_object``, ``list_objects``:
https://min.io/docs/minio/linux/developers/python/API.html)

Assembly is deterministic, so a retry overwrites with identical bytes, and a retry after the parts
were deleted finds the assembled object and reports it as it is. Pure layout (:func:`plan`) and
the header are separate from the storage calls so each is tested on its own. No SQL here.
"""

from __future__ import annotations

import hashlib
import logging
import struct
import tempfile
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any
from typing import BinaryIO
from typing import Final
from typing import cast

from app.core.config import settings
from app.core.pipeline_constants import SAMPLE_RATE
from app.engine_client import media as engine_media
from app.services.live import archive_keys as keys
from app.services.storage.minio_service import delete_prefix
from app.services.storage.minio_service import minio_client
from app.services.storage.minio_service import object_exists_and_size
from app.services.storage.minio_service import open_object_stream

logger = logging.getLogger(__name__)

BYTES_PER_SAMPLE: Final = 2
WAV_HEADER_BYTES: Final = 44
#: A RIFF chunk size is 32 bits, so the data (header excluded) must leave room for the 36 bytes
#: the size also counts. 37 hours of 16 kHz mono; a longer session is refused, never truncated.
MAX_DATA_BYTES: Final = 0xFFFFFFFF - (WAV_HEADER_BYTES - 8)
#: minio-py's multipart part of an upload of unknown length (5 MiB minimum; one part in memory).
PART_SIZE: Final = 16 * 1024 * 1024
READ_CHUNK: Final = 1024 * 1024
#: The work file's type.
CONTENT_TYPE: Final = "audio/wav"
#: The recording's type, as the file row stores it (the engine names the same for the FLAC).
RECORDING_CONTENT_TYPE: Final = "audio/flac"
#: The engine's deadline for encoding (the task's soft limit is 1800 s).
RENDER_TIMEOUT_S: Final = 1500.0

_SILENCE: Final = bytes(READ_CHUNK)


class AssemblyError(Exception):
    """The segments cannot be laid out as one recording (an overlap, a size no WAV can carry)."""


class NothingToAssembleError(AssemblyError):
    """No segment and no assembled object: the session recorded no audio."""


@dataclass(frozen=True)
class Segment:
    """One engine segment object: where it starts in session time and how long its body is."""

    first_sample: int
    key: str
    size_bytes: int

    @property
    def samples(self) -> int:
        """Whole samples in the body (a trailing odd byte is not a sample)."""
        return self.size_bytes // BYTES_PER_SAMPLE

    @property
    def end(self) -> int:
        """The sample after the segment's last."""
        return self.first_sample + self.samples


@dataclass(frozen=True)
class Step:
    """One run of the output: a segment's samples, or ``segment is None`` for silence."""

    first_sample: int
    samples: int
    segment: Segment | None


@dataclass(frozen=True)
class AssemblyPlan:
    """The recording laid out in time order."""

    steps: tuple[Step, ...]
    total_samples: int

    @property
    def data_bytes(self) -> int:
        """PCM bytes of the assembled file (its header excluded)."""
        return self.total_samples * BYTES_PER_SAMPLE

    @property
    def holes(self) -> tuple[tuple[int, int], ...]:
        """``(first_sample, samples)`` of every span filled with silence."""
        return tuple((s.first_sample, s.samples) for s in self.steps if s.segment is None)


@dataclass(frozen=True)
class EngineReport:
    """What the engine says it wrote (``SessionEnded``); empty when it never got to say (a crash).

    Attributes:
        total_samples: Samples in the session's PCM stream, holes counted; ``None`` when unknown.
        segments: Segment objects the engine wrote; ``None`` when unknown.
        pcm_sha256: SHA-256 hex of that stream with holes as zero samples; ``""`` when unknown.
        holes: ``(first_sample, samples)`` spans no segment holds.
        complete: The engine's verdict: every sample is in a segment.
    """

    total_samples: int | None = None
    segments: int | None = None
    pcm_sha256: str = ""
    holes: tuple[tuple[int, int], ...] = ()
    complete: bool = False

    @property
    def recorded_audio(self) -> bool:
        """Whether the engine wrote any segment (an unknown report is given the benefit)."""
        return self.segments is None or self.segments > 0

    def as_json(self) -> dict[str, Any]:
        """The session row's ``archive`` document for the segments layout."""
        return {
            "layout": "segments",
            "total_samples": self.total_samples,
            "segments": self.segments,
            "pcm_sha256": self.pcm_sha256,
            "holes": [list(h) for h in self.holes],
            "complete": self.complete,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any] | None) -> EngineReport | None:
        """The report stored by :meth:`as_json`; ``None`` for a legacy or absent document."""
        if not data or data.get("layout") != "segments":
            return None
        return cls(
            total_samples=data.get("total_samples"),
            segments=data.get("segments"),
            pcm_sha256=str(data.get("pcm_sha256") or ""),
            holes=tuple((int(a), int(n)) for a, n in data.get("holes") or ()),
            complete=bool(data.get("complete")),
        )


@dataclass(frozen=True)
class AssembledArchive:
    """What assembly left in the bucket.

    Attributes:
        object_key: ``live/<file_uuid>/audio.flac``.
        size_bytes: Its size.
        pcm_sha256: SHA-256 hex of the PCM as written; ``""`` for an object found already
            assembled (a retry after the parts were deleted).
        total_samples: Samples written; ``None`` for an object found already assembled.
        holes: Spans filled with silence.
        complete: Every sample came from a segment and the engine's hash matched; ``None`` for
            an object found already assembled (the first run recorded the verdict).
    """

    object_key: str
    size_bytes: int
    pcm_sha256: str
    total_samples: int | None
    holes: tuple[tuple[int, int], ...] = field(default=())
    complete: bool | None = None


def wav_header(data_bytes: int) -> bytes:
    """The 44-byte canonical header of 16 kHz mono 16-bit PCM carrying ``data_bytes`` of audio."""
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        data_bytes + WAV_HEADER_BYTES - 8,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        SAMPLE_RATE,
        SAMPLE_RATE * BYTES_PER_SAMPLE,
        BYTES_PER_SAMPLE,
        16,
        b"data",
        data_bytes,
    )


def plan(segments: list[Segment], total_samples: int | None = None) -> AssemblyPlan:
    """Lay the segments out in time order, with silence of exact length in every hole.

    Args:
        segments: The engine's segments, any order.
        total_samples: The engine's reported length; silence pads the tail up to it. ``None``
            (a crash) ends the recording at the last segment.

    Raises:
        AssemblyError: Two segments overlap (the keys are positions and are written once, so
            this is corruption, not something to guess around), or the recording is longer than
            a WAV file can hold.
        NothingToAssembleError: No segment holds any audio.
    """
    steps: list[Step] = []
    cursor = 0
    for segment in sorted(segments, key=lambda s: s.first_sample):
        if segment.samples == 0:
            continue
        if segment.first_sample < cursor:
            raise AssemblyError(
                f"segment at sample {segment.first_sample} overlaps audio up to {cursor}"
            )
        if segment.first_sample > cursor:
            steps.append(Step(cursor, segment.first_sample - cursor, None))
        steps.append(Step(segment.first_sample, segment.samples, segment))
        cursor = segment.end
    if not steps:
        raise NothingToAssembleError("no segment holds any audio")
    if total_samples is not None and total_samples > cursor:
        steps.append(Step(cursor, total_samples - cursor, None))
        cursor = total_samples
    if cursor * BYTES_PER_SAMPLE > MAX_DATA_BYTES:
        raise AssemblyError(f"{cursor} samples do not fit one WAV file")
    return AssemblyPlan(tuple(steps), cursor)


def list_segments(file_uuid: str) -> list[Segment]:
    """Every segment object under ``live-parts/<file_uuid>/``, in key (time) order.

    A key that does not parse as a segment of this file is skipped and logged, never trusted.

    Raises:
        STORAGE_UNAVAILABLE_ERRORS: The bucket could not be listed (never read as "no parts").
    """
    found: list[Segment] = []
    for obj in minio_client.list_objects(
        settings.MEDIA_BUCKET_NAME, prefix=keys.parts_prefix(file_uuid), recursive=True
    ):
        key = str(obj.object_name)
        if key == keys.work_key(file_uuid):
            continue
        parsed = keys.parse_segment_key(key)
        if parsed is None or parsed[0] != file_uuid or getattr(obj, "is_delete_marker", False):
            logger.warning("Skipping %r under the live parts of file %s", key, file_uuid)
            continue
        found.append(Segment(parsed[1], key, int(obj.size or 0)))
    return sorted(found, key=lambda s: s.first_sample)


def has_segments(file_uuid: str) -> bool:
    """Whether at least one parsable segment exists (the sweeper's "is there anything to assemble")."""
    return bool(list_segments(file_uuid))


def _pcm_chunks(
    layout: AssemblyPlan, open_stream: Callable[[str], Iterator[bytes]]
) -> Iterator[bytes]:
    for step in layout.steps:
        remaining = step.samples * BYTES_PER_SAMPLE
        if step.segment is None:
            while remaining:
                take = min(remaining, len(_SILENCE))
                yield _SILENCE[:take]
                remaining -= take
            continue
        for chunk in open_stream(step.segment.key):
            piece = chunk[:remaining]
            remaining -= len(piece)
            if piece:
                yield piece
        if remaining:
            raise AssemblyError(f"{step.segment.key} is shorter than it was listed")


class _AssemblyStream:
    """A file-like over header + PCM chunks for minio-py; hashes the PCM as it goes by."""

    def __init__(self, header: bytes, pcm: Iterator[bytes]) -> None:
        self._pending = bytearray(header)
        self._pcm = pcm
        self._hash = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        while (size < 0 or len(self._pending) < size) and (chunk := next(self._pcm, None)):
            self._hash.update(chunk)
            self._pending += chunk
        take = len(self._pending) if size < 0 else min(size, len(self._pending))
        out = bytes(self._pending[:take])
        del self._pending[:take]
        return out

    def pcm_sha256(self) -> str:
        return self._hash.hexdigest()


def encode_flac(wav_key: str, flac_key: str) -> int:
    """Have the engine encode the stored WAV ``wav_key`` as FLAC and store it at ``flac_key``.

    Returns:
        The FLAC's size in bytes.

    Raises:
        AssemblyError: The engine answered with something other than FLAC.
        EngineError: The engine could not encode (``MediaUnavailableError`` when it does not
            serve FLAC export: retry once it does).
        STORAGE_UNAVAILABLE_ERRORS: The store could not answer.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "audio.flac"
        with path.open("wb") as out:
            exported = engine_media.render_audio_export(
                engine_media.object_source(wav_key),
                out,
                audio_format="flac",
                audio_stream_index=None,
                timeout_s=RENDER_TIMEOUT_S,
            )
        if exported.extension != "flac":
            raise AssemblyError(f"the engine wrote {exported.extension!r}, not flac")
        minio_client.fput_object(
            settings.MEDIA_BUCKET_NAME, flac_key, str(path), content_type=exported.content_type
        )
        return path.stat().st_size


def assemble(
    file_uuid: str,
    expected: EngineReport | None = None,
    *,
    encode: Callable[[str, str], int] = encode_flac,
) -> AssembledArchive:
    """Write ``live/<file_uuid>/audio.flac`` from the parts; the parts are left for the caller.

    Args:
        file_uuid: The file's public id.
        expected: The engine's report, or ``None`` after a crash.
        encode: ``(work key, recording key) -> size``: the encoder (a seam for tests).

    Returns:
        What is in the bucket. A hash mismatch or a hole makes ``complete`` false and is logged;
        the audio is kept either way.

    Raises:
        NothingToAssembleError: No segment and no assembled object.
        AssemblyError: The segments overlap or are too long for the WAV work file.
        STORAGE_UNAVAILABLE_ERRORS: The store could not answer (retry the whole call).
        EngineError: The engine could not encode (retry the whole call).
    """
    key = keys.archive_key(file_uuid)
    segments = list_segments(file_uuid)
    if not segments:
        size = object_exists_and_size(key)
        if size is None:
            raise NothingToAssembleError(f"nothing recorded for file {file_uuid}")
        return AssembledArchive(key, size, "", None)
    layout = plan(segments, expected.total_samples if expected else None)
    stream = _AssemblyStream(
        wav_header(layout.data_bytes),
        _pcm_chunks(layout, lambda k: open_object_stream(k, chunk_bytes=READ_CHUNK)),
    )
    work = keys.work_key(file_uuid)
    minio_client.put_object(
        settings.MEDIA_BUCKET_NAME,
        work,
        cast(BinaryIO, stream),  # minio-py only calls read()
        length=-1,
        part_size=PART_SIZE,
        content_type=CONTENT_TYPE,
    )
    size = encode(work, key)
    digest = stream.pcm_sha256()
    holes = layout.holes
    reported = expected.pcm_sha256 if expected else ""
    hash_ok = bool(reported) and digest == reported
    if reported and not hash_ok:
        logger.error("Live archive of file %s does not match the engine's hash", file_uuid)
    complete = bool(expected and expected.complete) and hash_ok and not holes
    return AssembledArchive(key, size, digest, layout.total_samples, holes, complete)


def delete_parts(file_uuid: str, assembled: AssembledArchive) -> None:
    """Delete the parts (and the work file) once the recording is confirmed in the bucket at its size.

    Raises:
        AssemblyError: The assembled object is missing or has another size (the parts stay).
        StorageError: The delete left a version behind or the store gave no answer.
    """
    if object_exists_and_size(assembled.object_key) != assembled.size_bytes:
        raise AssemblyError(f"assembled object of file {file_uuid} is not in the bucket")
    delete_prefix(keys.parts_prefix(file_uuid))
