"""Parse ``release-manifest.txt`` the way its shell consumers do."""

from __future__ import annotations

from pathlib import Path


def manifest_entries(manifest: Path) -> list[tuple[str, set[str]]]:
    """``(path, flags)`` per entry: tab-separated, comma-separated flags, ``#`` comments."""
    entries: list[tuple[str, set[str]]] = []
    for raw in manifest.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        path = parts[0].strip()
        flags = set()
        if len(parts) > 1 and parts[1].strip():
            flags = {f.strip() for f in parts[1].split(",") if f.strip()}
        entries.append((path, flags))
    return entries
