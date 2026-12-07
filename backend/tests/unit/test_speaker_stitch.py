"""speaker_stitch: clip extraction, composition, rendering and manifest reproducibility.

A synthetic corpus (one sine tone per speaker, same layout as the AMI/ICSI trees) proves the
mechanics; the committed manifests are checked against the real references when the dataset
is mounted (``/mnt/nas/datasets/speech``).
"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_stitch import clips as clips_mod
from speaker_stitch.audio import SAMPLE_RATE
from speaker_stitch.compose import PATTERNS
from speaker_stitch.compose import ComposeParams
from speaker_stitch.compose import compose
from speaker_stitch.render import build_manifest
from speaker_stitch.render import render
from speaker_stitch.render import render_samples
from speaker_stitch.render import rttm_text
from speaker_stitch.stitch import STANDARD_SET

MANIFEST_DIR = _SCRIPTS / "speaker_stitch" / "manifests"
REAL_ROOT = clips_mod.DEFAULT_ROOT


def _freq(speaker: str) -> float:
    return 300.0 + 120.0 * int(speaker[-2:])


def _write_corpus(root: Path) -> None:
    """Two AMI-like meetings (test, train) of 4 speakers each; turns abut, some overlap."""
    (root / "ami" / "audio").mkdir(parents=True)
    (root / "ami" / "references").mkdir(parents=True)
    rows = []
    rng = np.random.default_rng(0)
    for m, (meeting, split, base) in enumerate((("MT001a", "test", 0), ("MT002a", "train", 4))):
        n_turns, turn_s = 48, 4.0
        wav = np.zeros(int((n_turns * turn_s + 2) * SAMPLE_RATE))
        lines = []
        for k in range(n_turns):
            spk = f"SP{base + k % 4:02d}"
            s = k * turn_s
            e = s + turn_s + (1.0 if k % 12 == 5 else 0.0)  # every 12th turn runs into the next
            i0, i1 = int(s * SAMPLE_RATE), int(e * SAMPLE_RATE)
            t = np.arange(i1 - i0) / SAMPLE_RATE
            wav[i0:i1] += 0.3 * np.sin(2 * np.pi * _freq(spk) * t) + 0.01 * rng.standard_normal(
                i1 - i0
            )
            lines.append(f"SPEAKER {meeting} 1 {s:.3f} {e - s:.3f} <NA> <NA> {spk} <NA> <NA>")
        path = root / "ami" / "audio" / f"{meeting}.Mix-Headset.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes((np.clip(wav, -1, 1) * 32767).astype("<i2").tobytes())
        (root / "ami" / "references" / f"{meeting}.rttm").write_text("\n".join(lines) + "\n")
        rows.append(
            {
                "dataset": "ami",
                "meeting_id": meeting,
                "audio_path": f"ami/audio/{meeting}.Mix-Headset.wav",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "duration_s": f"{len(wav) / SAMPLE_RATE:.3f}",
                "split": split,
                "reference_rttm": f"ami/references/{meeting}.rttm",
            }
        )
    with (root / "MANIFEST.tsv").open("w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter="\t")
        wr.writeheader()
        wr.writerows(rows)


@pytest.fixture(scope="module")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("corpus")
    _write_corpus(root)
    return root


def _plan(corpus: Path, pattern: str, n: int = 4, source: str = "ami:test", **kw):
    cat = clips_mod.load_catalogue(corpus, [clips_mod.Source.parse(source)])
    params = ComposeParams(
        pattern=pattern,
        n_speakers=n,
        seed=kw.pop("seed", 3),
        min_clips=1,
        return_gap_s=kw.pop("return_gap_s", 10.0),
        monologue_s=kw.pop("monologue_s", 30.0),
        **kw,
    )
    keys, placements, stats = compose(cat, params)
    manifest = build_manifest(
        f"{pattern}_{n}",
        keys,
        placements,
        stats,
        [source],
        {"guard_s": 0.5, "min_clip_s": 0.4, "max_clip_s": 15.0},
        -26.0,
        10.0,
    )
    return manifest, placements


def _turns(corpus: Path, meeting: str) -> list[tuple[float, float, str]]:
    turns: list[tuple[float, float, str]] = clips_mod.read_reference(
        corpus / "ami" / "references" / f"{meeting}.rttm"
    )
    return turns


def _assert_single_speaker(manifest: dict, turns_of) -> None:
    for p in manifest["placements"]:
        s, e = p["src_start"] / SAMPLE_RATE, (p["src_start"] + p["n_samples"]) / SAMPLE_RATE
        spk = next(
            x["speaker_key"] for x in manifest["speakers"] if x["label"] == p["label"]
        ).split(":", 1)[1]
        for ts, te, who in turns_of(p["meeting"]):
            if who != spk:
                assert te <= s or ts >= e, f"{p['label']} {s}-{e} overlaps {who} {ts}-{te}"


def test_single_speaker_intervals_respect_guard() -> None:
    turns = [(0.0, 10.0, "A"), (8.0, 12.0, "B")]
    out = clips_mod.single_speaker_intervals(turns, guard_s=0.5, min_len_s=1.0, max_len_s=50)
    assert out["A"] == [(0.0, 7.5)]
    assert out["B"] == [(10.5, 12.0)]


def test_long_intervals_are_cut_to_max_len() -> None:
    out = clips_mod.single_speaker_intervals([(0.0, 40.0, "A")], 0.5, 1.0, 15.0)
    assert len(out["A"]) == 3
    assert all(e - s <= 15.0 for s, e in out["A"])


def test_catalogue_clips_are_single_speaker_and_split_filtered(corpus: Path) -> None:
    cat = clips_mod.load_catalogue(corpus, [clips_mod.Source.parse("ami:test")])
    assert {c.meeting for v in cat.values() for c in v} == {"MT001a"}
    assert len(cat) == 4
    for key, clips in cat.items():
        for c in clips:
            s, e = c.start / SAMPLE_RATE, (c.start + c.n_samples) / SAMPLE_RATE
            for ts, te, who in _turns(corpus, c.meeting):
                if who != key.split(":")[1]:
                    assert te <= s or ts >= e


@pytest.mark.parametrize("pattern", PATTERNS)
def test_pattern_invariants(corpus: Path, pattern: str) -> None:
    manifest, placements = _plan(corpus, pattern)
    labels = [s["label"] for s in manifest["speakers"]]
    keys = [s["speaker_key"] for s in manifest["speakers"]]
    assert len(set(labels)) == len(set(keys)) == 4
    assert {p.label for p in placements} == set(labels)
    _assert_single_speaker(manifest, lambda m: _turns(corpus, m))
    ends = [p.offset + p.n_samples for p in placements]
    assert manifest["total_samples"] > max(ends)


def test_round_robin_order(corpus: Path) -> None:
    _, placements = _plan(corpus, "round_robin", turns_per_speaker=3)
    seq = [p.label for p in placements]
    assert seq == ["S1", "S2", "S3", "S4"] * 3 or seq == [f"S0{i}" for i in (1, 2, 3, 4)] * 3


def test_random_turns_never_repeat_adjacent_when_avoidable(corpus: Path) -> None:
    _, placements = _plan(corpus, "random_turns", turns_per_speaker=3)
    seq = [p.label for p in placements]
    assert len(seq) == 12
    assert all(a != b for a, b in zip(seq, seq[1:], strict=False))


def test_return_after_gap_keeps_the_gap(corpus: Path) -> None:
    manifest, _ = _plan(corpus, "return_after_gap", return_gap_s=12.0)
    assert manifest["stats"]["return_gaps_s"]
    assert min(manifest["stats"]["return_gaps_s"]) >= 12.0


def test_interjections_are_short(corpus: Path) -> None:
    _, placements = _plan(corpus, "interjections", seed=5)
    short = [p for p in placements if p.n_samples <= SAMPLE_RATE]
    assert len(short) >= 1, "expected at least one interjection of <= 1 s"


def test_long_monologue_run(corpus: Path) -> None:
    _, placements = _plan(corpus, "long_monologue", monologue_s=30.0)
    run = best = 0
    prev = None
    for p in placements:
        run = run + p.n_samples if p.label == prev else p.n_samples
        prev = p.label
        best = max(best, run)
    assert best / SAMPLE_RATE >= 30.0


def test_controlled_overlap_is_in_the_reference(corpus: Path) -> None:
    manifest, placements = _plan(
        corpus, "round_robin", turns_per_speaker=3, overlap_s=1.0, overlap_every=3
    )
    assert manifest["stats"]["n_overlaps"] > 0
    idx = next(i for i, p in enumerate(placements) if p.overlap_prev)
    prev, cur = placements[idx - 1], placements[idx]
    assert prev.offset + prev.n_samples - cur.offset == SAMPLE_RATE


def test_too_many_speakers_is_an_error_not_a_silent_cap(corpus: Path) -> None:
    with pytest.raises(ValueError, match="only 4 are eligible"):
        _plan(corpus, "round_robin", n=5)
    manifest, _ = _plan(corpus, "round_robin", n=8, source="ami")
    assert len({s["speaker_key"] for s in manifest["speakers"]}) == 8


def test_manifest_reproduces_audio_bit_for_bit(corpus: Path, tmp_path: Path) -> None:
    manifest, _ = _plan(corpus, "random_turns")
    manifest.update(render(manifest, corpus, tmp_path / "a"))
    again = render(json.loads(json.dumps(manifest)), corpus, tmp_path / "b")
    assert again["audio_sha256"] == manifest["audio_sha256"]
    assert again["rttm_sha256"] == manifest["rttm_sha256"]
    other, _ = _plan(corpus, "random_turns", seed=99)
    assert render(other, corpus, tmp_path / "c")["audio_sha256"] != manifest["audio_sha256"]


def test_same_seed_gives_same_manifest(corpus: Path) -> None:
    first, _ = _plan(corpus, "interjections")
    second, _ = _plan(corpus, "interjections")
    assert first == second
    assert first["placements"], "an empty plan would make the equality vacuous"


def test_rendered_audio_carries_each_labelled_speakers_voice(corpus: Path) -> None:
    manifest, _ = _plan(corpus, "round_robin")
    audio = render_samples(manifest, corpus)
    assert len(manifest["placements"]) == 8
    key_of = {s["label"]: s["speaker_key"] for s in manifest["speakers"]}
    for p in manifest["placements"]:
        seg = audio[p["offset"] : p["offset"] + p["n_samples"]]
        spectrum = np.abs(np.fft.rfft(seg))
        peak_hz = np.argmax(spectrum) * SAMPLE_RATE / len(seg)
        want = _freq(key_of[p["label"]].split(":")[1])
        assert abs(peak_hz - want) < 10.0


def test_rttm_matches_placements_to_the_sample(corpus: Path) -> None:
    manifest, placements = _plan(corpus, "round_robin")
    lines = rttm_text(manifest).splitlines()
    assert len(lines) == len(placements)
    for line, p in zip(lines, sorted(placements, key=lambda q: (q.offset, q.label)), strict=True):
        f = line.split()
        assert abs(float(f[3]) - p.offset / SAMPLE_RATE) < 1e-6
        assert abs(float(f[4]) - p.n_samples / SAMPLE_RATE) < 1e-6
        assert f[7] == p.label


def test_render_refuses_changed_source(corpus: Path, tmp_path: Path) -> None:
    manifest, _ = _plan(corpus, "round_robin")
    manifest["placements"][0]["source_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="sha256"):
        render(manifest, corpus, tmp_path)


def test_clips_are_loudness_normalised(corpus: Path) -> None:
    manifest, _ = _plan(corpus, "round_robin")
    audio = render_samples(manifest, corpus)
    assert len(manifest["placements"]) == 8
    for p in manifest["placements"]:
        mid = audio[p["offset"] + 2000 : p["offset"] + p["n_samples"] - 2000]
        rms_db = 20 * np.log10(np.sqrt(np.mean(mid**2)))
        assert abs(rms_db - (-26.0)) < 1.0


# ---- committed manifests against the real references (dataset must be mounted) ----

_real = pytest.mark.skipif(
    not (REAL_ROOT / "MANIFEST.tsv").exists(), reason="speech corpora not mounted"
)


def _committed() -> list[Path]:
    return sorted(MANIFEST_DIR.glob("*.manifest.json"))


def test_standard_set_is_committed() -> None:
    assert {p.name for p in _committed()} == {f"{n}.manifest.json" for n, *_ in STANDARD_SET}


@_real
@pytest.mark.parametrize("path", _committed(), ids=lambda p: p.stem)
def test_committed_manifest_clips_are_single_speaker_in_the_reference(path: Path) -> None:
    manifest = json.loads(path.read_text())
    n = manifest["compose"]["n_speakers"]
    keys = [s["speaker_key"] for s in manifest["speakers"]]
    assert len(keys) == len(set(keys)) == n
    cache: dict[str, list[tuple[float, float, str]]] = {}

    def turns_of(meeting: str):
        ds = next(p["dataset"] for p in manifest["placements"] if p["meeting"] == meeting)
        return cache.setdefault(
            meeting, clips_mod.read_reference(REAL_ROOT / ds / "references" / f"{meeting}.rttm")
        )

    _assert_single_speaker(manifest, turns_of)
    known = {
        r["audio_path"]: r["sha256"]
        for r in csv.DictReader((REAL_ROOT / "MANIFEST.tsv").open(), delimiter="\t")
    }
    assert all(known[p["audio_rel"]] == p["source_sha256"] for p in manifest["placements"])


@_real
def test_smallest_committed_manifest_rerenders_to_the_recorded_sha(tmp_path: Path) -> None:
    path = min(_committed(), key=lambda p: p.stat().st_size)
    manifest = json.loads(path.read_text())
    got = render(manifest, REAL_ROOT, tmp_path)
    assert got["audio_sha256"] == manifest["audio_sha256"]
    assert got["rttm_sha256"] == manifest["rttm_sha256"]
