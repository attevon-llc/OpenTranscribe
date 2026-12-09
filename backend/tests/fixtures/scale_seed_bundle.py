"""A tiny in-memory seed library for the scale dataset builder's tests (no stack needed)."""

from __future__ import annotations

from pathlib import Path

from app.scripts.scale_dataset.bundle import SeedBundle
from app.scripts.scale_dataset.bundle import SeedDoc
from app.scripts.scale_dataset.bundle import SeedFile
from app.scripts.scale_dataset.bundle import SeedSegment
from app.scripts.scale_dataset.bundle import SeedSpeaker
from app.scripts.scale_dataset.bundle import write_bundle

DIM = 8


def _vec(i: int, dim: int) -> list[float]:
    raw = [((i + 1) * (j + 3)) % 7 + 1.0 for j in range(dim)]
    norm = sum(x * x for x in raw) ** 0.5
    return [x / norm for x in raw]


def seed_file(key: str, speakers: int = 2, segments: int = 4, dim: int = DIM) -> SeedFile:
    """One seed file whose text names its speakers, so substitution has something to change."""
    spk = [
        SeedSpeaker(name=f"SPEAKER_0{i}", display_name=f"Seedperson{i} Seedsurname{i}")
        for i in range(speakers)
    ]
    segs = [
        SeedSegment(
            speaker=spk[i % speakers]["name"],
            start_time=float(i * 5),
            end_time=float(i * 5 + 4),
            text=f"Seedperson{i % speakers} Seedsurname{i % speakers} said item {i} is done. "
            f"We will review it next week.",
            confidence=0.9,
            words=[{"word": "x", "start": 0.0, "end": 0.1}] if i == 0 else None,
        )
        for i in range(segments)
    ]
    docs = [
        SeedDoc(
            suffix=f"_{n}",
            source={
                "chunk_index": n,
                "content": " ".join(s["text"] for s in segs[n * 2 : n * 2 + 2]),
                "title": "Quarterly review with Seedperson0 Seedsurname0",
                "speaker": f"Seedperson{n % speakers} Seedsurname{n % speakers}",
                "speakers": [s["display_name"] for s in spk],
                "embedding": _vec(n, dim),
                "embedding_model": "test-model",
                "speaker_id": 999,
                "_speaker": spk[n % speakers]["name"],
                "profile_id": 5,
                "file_id": 1,
                "file_uuid": "seed",
                "user_id": 1,
            },
        )
        for n in range((segments + 1) // 2)
    ]
    return SeedFile(
        key=key,
        columns={
            "filename": "seed.mp3",
            "content_type": "audio/mpeg",
            "file_size": 1234,
            "duration": 120.0,
            "duration_source": "container",
            "language": "en",
            "summary_data": {"overview": "Seedperson0 Seedsurname0 led the review."},
            "summary_status": "completed",
            "media_format": "mp3",
            "codec": "mp3",
            "audio_channels": 2,
            "audio_sample_rate": 44100,
            "title": "Quarterly review with Seedperson0 Seedsurname0",
            "storage_path": f"seed/{key}.mp3",
        },
        speakers=spk,
        segments=segs,
        docs=docs,
    )


def make_bundle(tmp_path: Path, files: int = 2, dim: int = DIM) -> SeedBundle:
    """Write and open a bundle of ``files`` seed files of different sizes."""
    seeds = [
        seed_file(f"seed-{i}", speakers=2 + i % 2, segments=4 + 2 * i, dim=dim)
        for i in range(files)
    ]
    path = write_bundle(tmp_path / "bundle", {"name": "unit"}, seeds)
    return SeedBundle.open(path)
