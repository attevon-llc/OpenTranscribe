"""Byte and wall-clock bounds for anything an ingest path pulls from outside.

One counter, two adapters. A remote share, a media server or a URL can return more bytes than it
listed, or stall; the tenant's upload ceiling and a deadline have to hold while the bytes arrive,
not after the whole file is on disk. :class:`TransferBudget` is the only place that counts;
:func:`copy_bounded` (file-like to file-like) and :func:`iter_bounded` (a chunk iterator such as
``requests.Response.iter_content``) are thin adapters over it.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from collections.abc import Iterator
from typing import BinaryIO

from app.core.exceptions import DomainError

_COPY_CHUNK = 1024 * 1024


class TransferLimitError(DomainError):
    """A transfer passed its byte ceiling or its deadline (413)."""

    status_code = 413


class TransferBudget:
    """What one transfer may consume: ``max_bytes`` (``None`` = unbounded) and ``deadline_s``."""

    def __init__(self, max_bytes: int | None, deadline_s: float | None = None) -> None:
        """Start the clock now; ``deadline_s`` is wall-clock seconds from this call."""
        self.max_bytes = max_bytes
        self._expires = None if deadline_s is None else time.monotonic() + deadline_s
        self.received = 0

    def check_declared(self, size: int | None) -> None:
        """Refuse before any byte moves when the source already states a size over the ceiling."""
        if self.max_bytes is not None and size is not None and size > self.max_bytes:
            raise TransferLimitError(
                f"The file exceeds the maximum size of {self.max_bytes} bytes."
            )

    def add(self, n: int) -> None:
        """Count ``n`` received bytes; raise as soon as the ceiling or the deadline is passed."""
        self.received += n
        if self.max_bytes is not None and self.received > self.max_bytes:
            raise TransferLimitError(
                f"The file exceeds the maximum size of {self.max_bytes} bytes."
            )
        if self._expires is not None and time.monotonic() > self._expires:
            raise TransferLimitError("The transfer took longer than the allowed time.")


def iter_bounded(chunks: Iterable[bytes], budget: TransferBudget) -> Iterator[bytes]:
    """Yield ``chunks`` unchanged, counting each against ``budget``."""
    for chunk in chunks:
        budget.add(len(chunk))
        yield chunk


def copy_bounded(
    src: BinaryIO, dst: BinaryIO, budget: TransferBudget, chunk_size: int = _COPY_CHUNK
) -> int:
    """Copy ``src`` to ``dst`` in chunks under ``budget``; return the bytes written."""
    written = 0
    for chunk in iter_bounded(iter(lambda: src.read(chunk_size), b""), budget):
        dst.write(chunk)
        written += len(chunk)
    return written
