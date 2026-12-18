"""Multi-part split-recording detection and engine stitching.

Dropped VTC/podcast connections produce recordings split as ``name_P001.ext``,
``name_P002.ext`` … This module groups such parts (by base name + extension,
within a time window), and stitches them in the engine — stream-copy when the
parts share codec/params, re-encode otherwise. It never invents content: a lone
part imports as a normal standalone file.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

from app.engine_client import media as engine_media
from app.services.watch_sources.base import RemoteFileInfo

logger = logging.getLogger(__name__)

_STITCH_TIMEOUT_S = 3600.0


@dataclass
class MultipartGroup:
    """A set of parts believed to belong to one recording session."""

    base_name: str
    extension: str
    parts: list[tuple[int, RemoteFileInfo]] = field(default_factory=list)
    is_complete: bool = False

    @property
    def ordered_files(self) -> list[RemoteFileInfo]:
        """The parts in part-number order."""
        return [fi for _, fi in sorted(self.parts, key=lambda p: p[0])]

    @property
    def max_part(self) -> int:
        """The highest part number."""
        return max((n for n, _ in self.parts), default=0)


def parse_part(regex: str, filename: str) -> tuple[str, int, str] | None:
    r"""Return ``(base_name, part_number, extension)`` or None if no match.

    The regex must expose three groups: base name, zero-padded part number,
    and extension (including the dot) — the default
    ``^(.+?)_P(\d{3})(\.[^.]+)$`` does.
    """
    try:
        m = re.match(regex, filename)
    except re.error as e:
        raise ValueError(f"Invalid multipart regex: {e}") from e
    if not m or len(m.groups()) < 3:
        return None
    base, part, ext = m.group(1), m.group(2), m.group(3)
    try:
        return base, int(part), ext
    except ValueError:
        return None


def detect_groups(
    files: list[RemoteFileInfo],
    regex: str,
    time_window_hours: int = 24,
) -> tuple[list[MultipartGroup], list[RemoteFileInfo]]:
    """Split ``files`` into multi-part groups and standalone files.

    Files whose names don't match the regex are standalone. Matching files are
    grouped by ``(base_name, extension)``; a group whose parts span more than
    ``time_window_hours`` is treated as separate sessions and its parts fall
    back to standalone (different recordings reusing a base name).
    """
    grouped: dict[tuple[str, str], list[tuple[int, RemoteFileInfo]]] = {}
    standalone: list[RemoteFileInfo] = []

    for fi in files:
        parsed = parse_part(regex, fi.name)
        if not parsed:
            standalone.append(fi)
            continue
        base, part_num, ext = parsed
        grouped.setdefault((base, ext), []).append((part_num, fi))

    groups: list[MultipartGroup] = []
    window_seconds = time_window_hours * 3600
    for (base, ext), parts in grouped.items():
        if len(parts) == 1:
            # A lone part is not a group — import as standalone.
            standalone.append(parts[0][1])
            continue

        # Enforce the time window: if mtimes span more than the window, these
        # are different sessions reusing the base name — don't stitch.
        mtimes = [fi.modified_time for _, fi in parts if fi.modified_time]
        if mtimes and (max(mtimes) - min(mtimes)).total_seconds() > window_seconds:
            logger.info(
                "Multipart group %s spans > %dh — treating parts as standalone",
                base,
                time_window_hours,
            )
            standalone.extend(fi for _, fi in parts)
            continue

        part_numbers = sorted(n for n, _ in parts)
        is_complete = part_numbers == list(range(1, len(part_numbers) + 1))
        groups.append(
            MultipartGroup(base_name=base, extension=ext, parts=parts, is_complete=is_complete)
        )

    return groups, standalone


def generate_stitched_filename(base_name: str, extension: str) -> str:
    """Clean output name for a stitched recording (no ``_P###`` suffix)."""
    return f"{base_name}{extension}"


def stitch_files(scratch_parts: list[str], output_path: str, *, extension: str) -> None:
    """Join the ordered ``scratch_parts`` into ``output_path`` through the engine.

    The engine picks stream-copy or a libx264/AAC re-encode from the parts' first video and
    audio streams, writes the concat list itself and refuses a path with a line break.

    Args:
        scratch_parts: Part paths on the shared scratch volume, in playing order.
        output_path: Where the joined file is written.
        extension: The result's extension with its dot; the engine picks the container.

    Raises:
        ValueError: ``scratch_parts`` is empty.
        EngineError: The engine failed or refused the join.
    """
    if not scratch_parts:
        raise ValueError("no parts to stitch")
    container = extension.lstrip(".").lower()
    with Path(output_path).open("wb") as out:
        written = engine_media.stitch(
            scratch_parts, out, extension=container, timeout_s=_STITCH_TIMEOUT_S
        )
    if written <= 0:
        raise RuntimeError("the engine returned an empty stitched file")
