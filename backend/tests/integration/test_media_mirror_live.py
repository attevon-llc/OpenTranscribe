"""Live-stack integration test for the media mirror (issue #242).

Runs a **bounded** incremental mirror against the dev stack's real MinIO into a pytest tmp
folder, asserting the copied/skipped/excluded/never-deleted semantics end-to-end.

The source is a uuid-named THROWAWAY bucket that ``settings.MEDIA_BUCKET_NAME`` is pointed at
for the test and that the test seeds itself (D-068): the gate never depends on what the dev
media bucket happens to hold, and the real media bucket is never listed, read or written. The
bucket is emptied and removed in a ``finally``; a killed run leaves a name the test-artifact
sweep recognises (``scripts/lib/test_artifact_sweep.py``).

Gated the same way as the other MinIO-backed tests: conftest TCP-probes
localhost:5178 and sets SKIP_S3 accordingly.

Run: cd backend && PYTHONPATH=. pytest -m integration tests/integration/test_media_mirror_live.py -v
"""

from __future__ import annotations

import io
import os
import uuid as uuid_pkg
from collections.abc import Iterator

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("SKIP_S3", "True").lower() == "true",
        reason="MinIO not reachable (the resolved stack publishes none) — live mirror test needs the dev stack",
    ),
]

MAX_OBJECTS = 10
MAX_OBJECT_BYTES = 5 * 1024 * 1024  # only mirror small objects in the test

#: Originals the mirror must copy (key -> body), in the media bucket's real key layout.
_MIRRORED = {
    "user_7/file_11/original.wav": b"RIFF" + b"\x00" * 60,
    "user_7/file_11/thumbnail.webp": b"thumb" * 9,
    "user_7/file_12/original.mp3": b"ID3" + b"\x01" * 125,
}
#: A regenerable key the mirror must count as excluded and never copy.
_EXCLUDED = {"temp/preprocess-11.wav": b"temp" * 8}


@pytest.fixture
def source_bucket(monkeypatch) -> Iterator[str]:
    """A seeded throwaway bucket the mirror reads; emptied and removed even on failure."""
    from minio.deleteobjects import DeleteObject

    from app.core.config import settings
    from app.services.storage.client import minio_client

    name = f"e2e-media-mirror-{uuid_pkg.uuid4().hex[:12]}"
    monkeypatch.setattr(settings, "MEDIA_BUCKET_NAME", name)
    try:
        minio_client.make_bucket(name)
        for key, body in {**_MIRRORED, **_EXCLUDED}.items():
            minio_client.put_object(name, key, io.BytesIO(body), len(body))
        yield name
    finally:
        # make_bucket may have failed after the server created it, so the cleanup keys on the
        # bucket existing, not on the fixture having reached the yield.
        if minio_client.bucket_exists(name):
            names = [
                DeleteObject(o.object_name) for o in minio_client.list_objects(name, recursive=True)
            ]
            if names:
                list(minio_client.remove_objects(name, names))
            minio_client.remove_bucket(name)


def _small_source(limit: int = MAX_OBJECT_BYTES) -> Iterator:
    """Source stream filtered to small objects (bounding bytes, not just count)."""
    from app.core.config import settings
    from app.services.backup import media_mirror_engine as eng

    for obj in eng.iter_source_objects(settings.MEDIA_BUCKET_NAME):
        if obj.size <= limit:
            yield obj


class _RecordingDestination:
    """FolderDestination wrapper that records which keys were copied."""

    def __init__(self, inner):
        self.inner = inner
        self.copied_keys: list[str] = []

    def lookup(self, key):
        return self.inner.lookup(key)

    def copy(self, obj):
        self.inner.copy(obj)
        self.copied_keys.append(obj.key)


def test_bounded_live_mirror_roundtrip(tmp_path, source_bucket):
    from app.services.backup import media_mirror_engine as eng

    dest_root = tmp_path / "mirror-dest"
    dest_root.mkdir()

    # A pre-existing destination file the mirror must NEVER touch or delete.
    sentinel = dest_root / "user_999" / "file_999" / "not-in-source.bin"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"pre-existing destination data")

    dest = _RecordingDestination(eng.FolderDestination(dest_root))

    # --- First pass: copies every seeded original, excludes the regenerable key. ---
    result = eng.execute_mirror(_small_source(), dest, throttle_ms=0, max_objects=MAX_OBJECTS)
    assert result["objects_failed"] == 0, result["errors"]
    assert result["objects_scanned"] == len(_MIRRORED) + len(_EXCLUDED)
    assert result["objects_excluded"] == len(_EXCLUDED)
    assert result["objects_copied"] == len(_MIRRORED)
    assert result["objects_skipped"] == 0
    assert sorted(dest.copied_keys) == sorted(_MIRRORED)

    # Every copied object landed byte-for-byte.
    for key, body in _MIRRORED.items():
        assert (dest_root / key).read_bytes() == body, f"copied object differs: {key}"

    # --- Second pass over the same source: fully incremental (nothing re-copied). ---
    dest2 = _RecordingDestination(eng.FolderDestination(dest_root))
    result2 = eng.execute_mirror(_small_source(), dest2, throttle_ms=0, max_objects=MAX_OBJECTS)
    assert result2["objects_failed"] == 0, result2["errors"]
    assert result2["objects_copied"] == 0, "second pass must skip already-mirrored objects"
    assert result2["objects_skipped"] == len(_MIRRORED)
    assert dest2.copied_keys == []

    # --- max_objects bounds the scan. ---
    dest3 = _RecordingDestination(eng.FolderDestination(dest_root))
    result3 = eng.execute_mirror(_small_source(), dest3, throttle_ms=0, max_objects=2)
    assert result3["objects_scanned"] == 2

    # --- Never-delete: the sentinel and every first-pass copy are still intact. ---
    assert sentinel.read_bytes() == b"pre-existing destination data"
    for key in _MIRRORED:
        assert (dest_root / key).is_file()

    # No excluded (regenerable) prefix ever landed in the destination.
    for path in dest_root.rglob("*"):
        rel = path.relative_to(dest_root).as_posix()
        assert not rel.startswith(eng.EXCLUDED_PREFIXES)
