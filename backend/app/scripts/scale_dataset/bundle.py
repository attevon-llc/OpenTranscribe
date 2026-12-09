"""The seed bundle: a small, hashed, self-contained library the fast path clones (plan 7.2).

Layout under ``loadtest-results/seed/<name>/``::

    manifest.json   bundle version, name, source, counts, embedding model and dimension
    files.jsonl     one record per seed file: row columns, speakers, segments and search documents
    files.idx       the byte offset of each record, so a clone reads one file without loading all
    phrasebook.json optional (copied in by ``seed-export --phrasebook``)
    shapes.json     optional JSON skeletons of the main GETs on a seed file (the verifier's item 5)
    SHA256SUMS      sha256 of every other file, checked on open

A bundle built from a private corpus stays local and is never committed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from typing import TypedDict

BUNDLE_VERSION = 1
MANIFEST = "manifest.json"
FILES = "files.jsonl"
INDEX = "files.idx"
PHRASEBOOK = "phrasebook.json"
SHAPES = "shapes.json"
SUMS = "SHA256SUMS"
_HASHED = (MANIFEST, FILES, INDEX, PHRASEBOOK, SHAPES)


class SeedSpeaker(TypedDict):
    """One speaker of a seed file; ``name`` is the diarization label that segments refer to."""

    name: str
    display_name: str | None


class SeedSegment(TypedDict):
    """One transcript segment; ``speaker`` is a ``SeedSpeaker.name`` or None."""

    speaker: str | None
    start_time: float
    end_time: float
    text: str
    confidence: float | None
    words: list[dict[str, Any]] | None


class SeedDoc(TypedDict):
    """One OpenSearch document of the file. ``suffix`` is the id after ``<file_uuid>``."""

    suffix: str
    source: dict[str, Any]


class SeedFile(TypedDict):
    """Everything the builder needs to clone one file."""

    key: str
    columns: dict[str, Any]
    speakers: list[SeedSpeaker]
    segments: list[SeedSegment]
    docs: list[SeedDoc]


class BundleError(RuntimeError):
    """The bundle is missing, malformed or fails its checksums."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write_bundle(
    out: Path,
    meta: dict[str, Any],
    files: Iterable[SeedFile],
    phrasebook: Path | None = None,
    shapes: dict[str, Any] | None = None,
) -> Path:
    """Write a bundle directory and return its path. ``meta`` is merged into the manifest."""
    out.mkdir(parents=True, exist_ok=True)
    offsets: list[int] = []
    counts = {"files": 0, "speakers": 0, "segments": 0, "docs": 0}
    shape: list[list[int]] = []  # per file: speakers, segments, docs (sizes clones without reading)
    with (out / FILES).open("wb") as fh:
        for rec in files:
            offsets.append(fh.tell())
            fh.write(json.dumps(rec, sort_keys=True).encode() + b"\n")
            counts["files"] += 1
            counts["speakers"] += len(rec["speakers"])
            counts["segments"] += len(rec["segments"])
            counts["docs"] += len(rec["docs"])
            shape.append([len(rec["speakers"]), len(rec["segments"]), len(rec["docs"])])
    (out / INDEX).write_text(json.dumps(offsets), encoding="utf-8")
    if phrasebook is not None:
        (out / PHRASEBOOK).write_bytes(phrasebook.read_bytes())
    if shapes is not None:
        (out / SHAPES).write_text(json.dumps(shapes, indent=2, sort_keys=True), encoding="utf-8")
    manifest = {"bundle_version": BUNDLE_VERSION, "counts": counts, "shape": shape, **meta}
    (out / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    sums = [f"{_sha256(out / n)}  {n}" for n in _HASHED if (out / n).exists()]
    (out / SUMS).write_text("\n".join(sums) + "\n", encoding="utf-8")
    return out


@dataclass(frozen=True)
class SeedBundle:
    """An opened, checksum-verified bundle."""

    path: Path
    manifest: dict[str, Any]
    offsets: tuple[int, ...]

    @classmethod
    def open(cls, path: Path) -> SeedBundle:
        """Open ``path`` and verify every listed file against ``SHA256SUMS``."""
        sums = path / SUMS
        if not sums.is_file():
            raise BundleError(f"{path} is not a seed bundle ({SUMS} missing)")
        for line in sums.read_text(encoding="utf-8").splitlines():
            digest, _, name = line.partition("  ")
            if not (path / name).is_file() or _sha256(path / name) != digest:
                raise BundleError(f"{name} does not match {SUMS}: the bundle is damaged")
        manifest = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
        if manifest.get("bundle_version") != BUNDLE_VERSION:
            raise BundleError(f"bundle_version {manifest.get('bundle_version')} is not supported")
        offsets = tuple(json.loads((path / INDEX).read_text(encoding="utf-8")))
        return cls(path, manifest, offsets)

    def shapes(self) -> dict[str, Any] | None:
        """The recorded GET shapes, or None when the bundle has none."""
        path = self.path / SHAPES
        if not path.is_file():
            return None
        loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return loaded

    @property
    def sha256(self) -> str:
        """One hash standing for the whole bundle (the hash of ``SHA256SUMS``)."""
        return _sha256(self.path / SUMS)

    def __len__(self) -> int:
        """Number of seed files."""
        return len(self.offsets)

    def get(self, i: int) -> SeedFile:
        """The ``i``-th seed file, read by offset."""
        with (self.path / FILES).open("rb") as fh:
            fh.seek(self.offsets[i])
            rec: SeedFile = json.loads(fh.readline())
        return rec

    def __iter__(self) -> Iterator[SeedFile]:
        """Every seed file in order, streamed."""
        with (self.path / FILES).open("rb") as fh:
            for line in fh:
                rec: SeedFile = json.loads(line)
                yield rec
