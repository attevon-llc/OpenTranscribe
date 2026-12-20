"""``tests/e2e/watch_seed.py``: the S3 watch import seeds content the library cannot already hold.

The import path skips a file whose imohash matches a file the admin already has. The e2e run keeps
``sample_short.wav`` (the committed clip) as a session-scoped owned file, so seeding the committed
bytes made the S3 import report ``skipped_duplicate`` instead of ``imported`` (wave run 4, shard
s2). These tests pin the hash difference with the app's own fingerprint function.
"""

from __future__ import annotations

import importlib
import io
import sys
import wave
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.services.files.imohash_service import compute_from_path

pytestmark = pytest.mark.unit


def _e2e_module(name: str) -> ModuleType:
    """An ``e2e/`` helper under the bare name the e2e suite imports it by."""
    e2e = str(Path(__file__).resolve().parents[2] / "e2e")
    if e2e not in sys.path:
        sys.path.insert(0, e2e)
    return importlib.import_module(name)


watch_seed = _e2e_module("watch_seed")


def _hash_of(data: bytes, tmp_path: Path, label: str) -> str:
    path = tmp_path / label
    path.write_bytes(data)
    return str(compute_from_path(str(path)))


@pytest.mark.parametrize("name", watch_seed.SEED_FILES)
def test_a_seeded_clip_hashes_differently_from_the_committed_file(
    name: str, tmp_path: Path
) -> None:
    committed = _hash_of((watch_seed.MEDIA_DIR / name).read_bytes(), tmp_path, "committed")

    seeded = _hash_of(watch_seed.unique_clip(name), tmp_path, "seeded")

    assert seeded != committed


@pytest.mark.parametrize("name", watch_seed.SEED_FILES)
def test_a_seeded_clip_is_still_a_wav_with_the_speech(name: str) -> None:
    with wave.open(str(watch_seed.MEDIA_DIR / name), "rb") as src:
        original = src.getparams()
        original_frames = src.readframes(original.nframes)

    with wave.open(io.BytesIO(watch_seed.unique_clip(name)), "rb") as clip:
        params = clip.getparams()
        frames = clip.readframes(clip.getnframes())

    assert (params.nchannels, params.sampwidth, params.framerate) == (
        original.nchannels,
        original.sampwidth,
        original.framerate,
    )
    assert 0 < original.nframes - params.nframes <= watch_seed._MAX_TRIM_FRAMES
    assert original_frames.startswith(frames)


def test_two_buckets_get_different_content(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Counter:
        def __init__(self) -> None:
            self.n = 0

        def __call__(self) -> Any:
            self.n += 1
            return watch_seed.uuid.UUID(int=self.n)

    monkeypatch.setattr(watch_seed.uuid, "uuid4", _Counter())

    assert watch_seed.unique_clip("fox_speech.wav") != watch_seed.unique_clip("fox_speech.wav")


class _FakeS3:
    def __init__(self) -> None:
        self.created: list[str] = []
        self.puts: dict[str, bytes] = {}

    def create_bucket(self, **kwargs: Any) -> None:
        self.created.append(kwargs["Bucket"])

    def put_object(self, **kwargs: Any) -> None:
        self.puts[kwargs["Key"]] = kwargs["Body"]


def test_create_bucket_seeds_no_committed_bytes(tmp_path: Path) -> None:
    client = _FakeS3()

    watch_seed.create_bucket(client, "e2e-watch-deadbeef")

    assert sorted(client.puts) == sorted(watch_seed.SEED_FILES)
    for name, body in client.puts.items():
        committed = (watch_seed.MEDIA_DIR / name).read_bytes()
        assert body != committed
        assert _hash_of(body, tmp_path, "seeded") != _hash_of(committed, tmp_path, "committed")
