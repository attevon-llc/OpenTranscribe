"""Write an export archive: a streamed ZIP of JSON members, hashed as it is written.

``zipfile.ZipFile`` (Python docs, "zipfile") writes to any object with ``write`` and ``tell``;
without ``seek`` it switches to streaming mode (data descriptors), so the archive's SHA-256 and
its size can be taken from the bytes as they pass instead of re-reading the file afterwards.
``ZipFile.open(name, "w", force_zip64=True)`` streams one member, so no member has to fit in
memory beyond the document the caller already built. The size cap is enforced inside ``write``:
an archive that would pass it fails (:class:`ExportTooLargeError`) and is never uploaded, so a
truncated archive cannot exist (issue #796).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any
from typing import BinaryIO

from pydantic import BaseModel

from app.core.privacy_defaults import PRIVACY_EXPORT_MAX_BYTES


class ExportTooLargeError(Exception):
    """The archive would pass ``PRIVACY_EXPORT_MAX_BYTES``."""


@dataclass(frozen=True)
class ArchiveResult:
    """What a finished archive is: its size and digest."""

    size_bytes: int
    sha256: str


class _CountingSink(io.RawIOBase):
    """Write-only, non-seekable stream: ``ZipFile`` streams into it; it counts, hashes and caps."""

    def __init__(self, handle: BinaryIO, max_bytes: int) -> None:
        """Wrap ``handle``; refuse any write that would take the total past ``max_bytes``."""
        super().__init__()
        self._handle = handle
        self._max = max_bytes
        self._hash = hashlib.sha256()
        self._written = 0

    def write(self, data: Any) -> int:
        """Append ``data`` to the file, the digest and the count; refuse past the cap."""
        chunk = bytes(data)
        if self._written + len(chunk) > self._max:
            raise ExportTooLargeError("export archive passed its size limit")
        self._hash.update(chunk)
        self._written += len(chunk)
        return self._handle.write(chunk)

    def tell(self) -> int:
        """Bytes written so far (``ZipFile`` records member offsets from it)."""
        return self._written

    def flush(self) -> None:
        """Flush the underlying file."""
        self._handle.flush()

    @property
    def written(self) -> int:
        """Total bytes written."""
        return self._written

    def hexdigest(self) -> str:
        """SHA-256 of everything written."""
        return self._hash.hexdigest()


class ArchiveWriter:
    """Context manager over one archive file; ``add_*`` writes a member, ``close`` finishes it."""

    def __init__(self, path: Path, *, max_bytes: int = PRIVACY_EXPORT_MAX_BYTES) -> None:
        """Prepare an archive at ``path`` (written when the context is entered)."""
        self._path = path
        self._max_bytes = max_bytes
        self._handle: BinaryIO | None = None
        self._sink: _CountingSink | None = None
        self._zip: zipfile.ZipFile | None = None
        self._names: set[str] = set()
        self.result: ArchiveResult | None = None

    def __enter__(self) -> ArchiveWriter:
        """Open the file and start the ZIP."""
        self._handle = self._path.open("wb")
        self._sink = _CountingSink(self._handle, self._max_bytes)
        self._zip = zipfile.ZipFile(self._sink, "w", zipfile.ZIP_DEFLATED, allowZip64=True)
        return self

    def add_text(self, name: str, text: str) -> None:
        """Write one UTF-8 member. A name used twice is a programming error."""
        if self._zip is None:
            raise RuntimeError("the archive is not open")
        if name in self._names:
            raise ValueError(f"duplicate archive member: {name}")
        self._names.add(name)
        with self._zip.open(name, "w", force_zip64=True) as member:
            member.write(text.encode("utf-8"))

    def add_model(self, name: str, model: BaseModel) -> None:
        """Write a Pydantic document as indented JSON under its wire names."""
        self.add_text(name, model.model_dump_json(by_alias=True, indent=2))

    def add_lines(self, name: str, models: Iterable[BaseModel]) -> int:
        """Write one JSON document per line (JSON Lines), streamed; returns how many."""
        if self._zip is None:
            raise RuntimeError("the archive is not open")
        if name in self._names:
            raise ValueError(f"duplicate archive member: {name}")
        self._names.add(name)
        count = 0
        with self._zip.open(name, "w", force_zip64=True) as member:
            for model in models:
                member.write(model.model_dump_json(by_alias=True).encode("utf-8") + b"\n")
                count += 1
        return count

    @property
    def members(self) -> int:
        """How many members have been written."""
        return len(self._names)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Finish the ZIP (and record the result) on success; release the handle on failure."""
        try:
            if self._zip is not None and self._sink is not None:
                if exc_type is None:
                    self._zip.close()
                    self._sink.flush()
                    self.result = ArchiveResult(self._sink.written, self._sink.hexdigest())
                else:
                    # Release the half-written archive's handle; its end record is never wanted.
                    with contextlib.suppress(ExportTooLargeError, OSError):
                        self._zip.close()
        finally:
            if self._handle is not None:
                self._handle.close()
