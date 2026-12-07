"""Writing a streamed file the engine sends in chunks, and checking it against its digest.

``MediaService.Render`` and ``MediaService.Redact`` both answer with data chunks and one closing
element that carries the size and the SHA-256 of everything sent; the file is only good when both
match.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import BinaryIO
from typing import Protocol

from app.engine_client.errors import EngineInternalError


class Chunk(Protocol):
    """The fields ``RenderResponse`` and ``RedactResponse`` share."""

    data: bytes
    last: bool
    bytes: int
    sha256: str


def write_chunks(chunks: Iterable[Chunk], out: BinaryIO, *, what: str) -> int:
    """Write the chunks to ``out`` and return the size in bytes.

    Args:
        chunks: The reply stream.
        out: Where the bytes go.
        what: What the file is, for the error text (``"rendition"``).

    Raises:
        EngineInternalError: The stream ended before its closing element, or the closing
            element's size or SHA-256 is not what arrived.
    """
    digest = hashlib.sha256()
    written = 0
    for chunk in chunks:
        if chunk.last:
            if chunk.bytes != written or chunk.sha256 != digest.hexdigest():
                raise EngineInternalError(
                    f"the {what} stream does not match its digest", status="INTERNAL"
                )
            return written
        out.write(chunk.data)
        digest.update(chunk.data)
        written += len(chunk.data)
    raise EngineInternalError(f"the {what} stream ended before its last chunk", status="INTERNAL")
