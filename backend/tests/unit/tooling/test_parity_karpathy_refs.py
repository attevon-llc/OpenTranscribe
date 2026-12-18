"""The Karpathy hand-labelled recording becomes ``ot-parity-ref/v1`` references the scorers accept."""

from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from parity import karpathy_ref
from parity import schema
from parity.build_word_refs import build_karpathy


def _wav(path: Path, seconds: float) -> None:
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(16000)
        fh.writeframes(b"\0\0" * int(16000 * seconds))


@pytest.fixture
def karpathy_dir(tmp_path: Path) -> Path:
    words = [
        {"start": 0.0, "end": 0.4, "word": " Code's", "speaker": "Sarah Guo"},
        {"start": 0.4, "end": 0.4, "word": "  ", "speaker": "Sarah Guo"},
        {"start": 0.5, "end": 0.9, "word": " not.", "speaker": "Andrej Karpathy"},
        {"start": 700.0, "end": 700.5, "word": " late", "speaker": "Sarah Guo"},
    ]
    (tmp_path / "reference.words.json").write_text(json.dumps(words))
    (tmp_path / "reference.rttm").write_text("SPEAKER f 1 0.0 1.0 <NA> <NA> Sarah Guo <NA> <NA>\n")
    _wav(tmp_path / "audio.wav", 800.0)
    _wav(tmp_path / "karpathy_10m.wav", 600.0)
    return tmp_path


def test_words_are_stripped_and_empty_words_dropped(karpathy_dir: Path) -> None:
    words = karpathy_ref.read_words(karpathy_dir / "reference.words.json")
    assert [w["w"] for w in words] == ["Code's", "not.", "late"]


def test_both_recordings_share_the_labels_and_differ_in_their_scored_region(
    karpathy_dir: Path,
) -> None:
    docs = karpathy_ref.build_references(karpathy_dir)
    assert set(docs) == {"karpathy_full", "karpathy_10m"}
    full, short = (schema.parse_reference(docs[k]) for k in ("karpathy_full", "karpathy_10m"))
    assert full.scored_region == (0.0, 800.0) and short.scored_region == (0.0, 600.0)
    assert [w.w for w in full.words] == [w.w for w in short.words]
    assert full.corpus == "karpathy" and full.turns_rttm == "reference.rttm"


def test_the_builder_writes_one_file_per_recording_with_digests(
    karpathy_dir: Path, tmp_path_factory
) -> None:
    out = tmp_path_factory.mktemp("refs")
    digests = build_karpathy(karpathy_dir, out)
    assert sorted(p for _, p in digests) == [
        "karpathy/karpathy_10m.json",
        "karpathy/karpathy_full.json",
    ]
    assert all((out / p).is_file() and len(d) == 64 for d, p in digests)
    again = build_karpathy(karpathy_dir, out)
    assert again == digests, "the same labels give byte-identical references"


def _run(*args: str) -> int:
    from parity.build_word_refs import main

    code: int = main(list(args))
    return code


def test_the_default_run_verifies_and_never_rewrites_the_manifest(
    karpathy_dir: Path, tmp_path_factory, capsys
) -> None:
    out = tmp_path_factory.mktemp("refs")
    manifest = tmp_path_factory.mktemp("sha") / "karpathy.sha256"
    common = [
        "--corpus",
        "karpathy",
        "--karpathy-dir",
        str(karpathy_dir),
        "--out-dir",
        str(out),
        "--karpathy-sha-manifest",
        str(manifest),
    ]
    assert _run(*common, "--write-manifest") == 0
    pinned = manifest.read_text()
    assert _run(*common) == 0, "refs equal to the pinned manifest verify"

    manifest.write_text(pinned.replace(pinned[:8], "deadbeef", 1))
    tampered = manifest.read_text()
    capsys.readouterr()
    assert _run(*common) != 0, "a mismatch must fail the run"
    assert manifest.read_text() == tampered, "verify mode must not touch the manifest"
    assert "karpathy/" in capsys.readouterr().err, "the mismatching file is named"


def test_a_missing_manifest_is_a_failure_not_a_silent_write(
    karpathy_dir: Path, tmp_path_factory
) -> None:
    out = tmp_path_factory.mktemp("refs")
    manifest = tmp_path_factory.mktemp("sha") / "absent.sha256"
    args = ["--corpus", "karpathy", "--karpathy-dir", str(karpathy_dir), "--out-dir", str(out)]
    assert _run(*args, "--karpathy-sha-manifest", str(manifest)) != 0
    assert not manifest.exists()
