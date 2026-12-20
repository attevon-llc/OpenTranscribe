"""speaker_stitch: clip extraction, composition, rendering and manifest reproducibility.

A synthetic corpus (one sine tone per speaker, five 0.5 s "words" per turn, room noise between
turns, same layout as the AMI/ICSI trees) proves the mechanics; the committed manifests are
checked against the real references when the dataset is mounted (``/mnt/nas/datasets/speech``).
Loudness uses a numpy stand-in for FFmpeg ``ebur128`` except in the one test that runs the real
filter from ``OT_FFMPEG_DIR``, else the host's pinned ``/opt/ffmpeg-9.1`` (skipped when neither exists).
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from scipy.stats import ks_2samp

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_stitch import clips as clips_mod
from speaker_stitch.audio import SAMPLE_RATE
from speaker_stitch.compose import PATTERNS
from speaker_stitch.compose import ComposeParams
from speaker_stitch.compose import ConversationModel
from speaker_stitch.compose import compose
from speaker_stitch.loudness import ffmpeg_loudness
from speaker_stitch.measure import load_stats
from speaker_stitch.plan import BuildRules
from speaker_stitch.plan import plan_manifest
from speaker_stitch.render import render
from speaker_stitch.render import render_samples
from speaker_stitch.render import rttm_text
from speaker_stitch.stitch import STANDARD_SET
from speaker_stitch.words import load_words

MANIFEST_DIR = _SCRIPTS / "speaker_stitch" / "manifests"
REAL_ROOT = clips_mod.DEFAULT_ROOT
MODEL = ConversationModel.from_stats(load_stats())
WORD_S, WORD_GAP_S, TURN_GAP_S, N_WORDS = 0.5, 0.1, 3.0, 5
TURN_S = N_WORDS * WORD_S + (N_WORDS - 1) * WORD_GAP_S


def _freq(speaker: str) -> float:
    return 300.0 + 120.0 * int(speaker[-2:])


def _fake_lufs(x: np.ndarray) -> float | None:
    """Test stand-in for ebur128: RMS in dBFS (monotone in level, deterministic)."""
    rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
    return None if rms < 1e-7 else 20.0 * np.log10(rms)


class Corpus:
    """A synthetic AMI-like tree plus the word timings the real NXT files would give."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.words: dict[str, dict[str, list[tuple[float, float]]]] = {}
        (root / "ami" / "audio").mkdir(parents=True)
        (root / "ami" / "references").mkdir(parents=True)
        rows = []
        rng = np.random.default_rng(0)
        for meeting, split, base in (("MT001a", "test", 0), ("MT002a", "train", 4)):
            n_turns = 40
            wav = 0.003 * rng.standard_normal(
                int((n_turns * (TURN_S + TURN_GAP_S) + 2) * SAMPLE_RATE)
            )
            lines: list[str] = []
            words: dict[str, list[tuple[float, float]]] = {}
            for k in range(n_turns):
                spk = f"SP{base + k % 4:02d}"
                s = 1.0 + k * (TURN_S + TURN_GAP_S)
                n_words = 1 if k % 5 == 4 else N_WORDS  # a few one-word turns ("yeah")
                dur = n_words * WORD_S + (n_words - 1) * WORD_GAP_S
                lines.append(f"SPEAKER {meeting} 1 {s:.3f} {dur:.3f} <NA> <NA> {spk} <NA> <NA>")
                for w in range(n_words):
                    ws = s + w * (WORD_S + WORD_GAP_S)
                    words.setdefault(spk, []).append((ws, ws + WORD_S))
                    i0, i1 = int(ws * SAMPLE_RATE), int((ws + WORD_S) * SAMPLE_RATE)
                    t = np.arange(i1 - i0) / SAMPLE_RATE
                    wav[i0:i1] += 0.3 * np.sin(2 * np.pi * _freq(spk) * t)
            self.words[meeting] = words
            path = root / "ami" / "audio" / f"{meeting}.Mix-Headset.wav"
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes((np.clip(wav, -1, 1) * 32767).astype("<i2").tobytes())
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

    def loader(self, dataset: str, meeting: str, turns):
        return self.words[meeting]

    def catalogue(self, source: str = "ami:test") -> clips_mod.Catalogue:
        return clips_mod.load_catalogue(
            self.root,
            [clips_mod.Source.parse(source)],
            words_loader=self.loader,
            min_len_s=0.4,
            quiet_min_s=1.5,
        )


@pytest.fixture(scope="module")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> Corpus:
    return Corpus(tmp_path_factory.mktemp("corpus"))


def _manifest(corpus: Corpus, pattern: str, n: int = 4, source: str = "ami:test", **kw):
    params = ComposeParams(
        pattern=pattern,
        n_speakers=n,
        seed=kw.pop("seed", 3),
        min_clips=1,
        turn_min_s=1.0,
        return_gap_s=kw.pop("return_gap_s", 10.0),
        monologue_s=kw.pop("monologue_s", 15.0),
        **kw,
    )
    rules = BuildRules(corpus.root, (source,))
    return plan_manifest(
        f"{pattern}_{n}", params, corpus.catalogue(source), MODEL, _fake_lufs, rules
    )


def _words_of(corpus: Corpus, meeting: str) -> list[tuple[float, float, str]]:
    return [(s, e, spk) for spk, ws in corpus.words[meeting].items() for s, e in ws]


def _segments_of(corpus: Corpus, meeting: str) -> list[tuple[float, float, str]]:
    turns: list[tuple[float, float, str]] = clips_mod.read_reference(
        corpus.root / "ami" / "references" / f"{meeting}.rttm"
    )
    return turns


def _assert_edges_clear(manifest: dict, words_of, segments_of) -> None:
    """No cut lands inside any speaker's word, and no other speaker talks inside a clip."""
    assert manifest["placements"]
    keys = {x["label"]: x["speaker_key"].split(":", 1)[1] for x in manifest["speakers"]}
    for p in manifest["placements"]:
        lo = (p["src_start"] - p["pre"]) / SAMPLE_RATE
        hi = (p["src_start"] + p["n_samples"] + p["post"]) / SAMPLE_RATE
        for ws, we, _ in words_of(p["meeting"]):
            assert not (ws < lo < we) and not (ws < hi < we), f"edge inside word {ws}-{we}"
        for ss, se, who in segments_of(p["meeting"]):
            if who != keys[p["label"]]:
                assert se <= lo or ss >= hi, f"{p['label']} {lo}-{hi} overlaps {who} {ss}-{se}"
        assert p["pre"] >= 0.1 * SAMPLE_RATE - 1 and p["post"] >= 0.1 * SAMPLE_RATE - 1


def test_single_speaker_intervals_respect_guard() -> None:
    turns = [(0.0, 10.0, "A"), (8.0, 12.0, "B")]
    out = clips_mod.single_speaker_intervals(turns, guard_s=0.5, min_len_s=1.0, max_len_s=50)
    assert out["A"] == [(0.0, 7.5)]
    assert out["B"] == [(10.5, 12.0)]


def test_long_intervals_are_cut_to_max_len() -> None:
    out = clips_mod.single_speaker_intervals([(0.0, 40.0, "A")], 0.5, 1.0, 15.0)
    assert len(out["A"]) == 3
    assert all(e - s <= 15.0 for s, e in out["A"])


def test_room_around_a_run_drops_clips_that_cannot_be_extended() -> None:
    core = (10.0, 12.0)
    own = (core[0], core[1])
    assert clips_mod._room(core, [(8.0, 9.95), own, (12.5, 13.0)], (0.0, 60.0), 0.3) == (
        pytest.approx(0.05),
        pytest.approx(0.3),
    )
    assert clips_mod._room(core, [(9.0, 10.5), (10.6, 12.0)], (0.0, 60.0), 0.3) == (0.0, 0.0)
    assert clips_mod._room((0.1, 2.0), [(0.1, 2.0)], (0.0, 60.0), 0.3)[0] == pytest.approx(0.1)


def test_word_runs_keep_whole_words_only() -> None:
    words = [(1.0, 1.4), (1.5, 1.9), (2.0, 2.4), (5.0, 5.4)]
    runs = clips_mod.word_runs(words, [(1.0, 2.2), (4.0, 6.0)], bridge_s=0.25)
    assert runs == [(1.0, 1.9), (5.0, 5.4)]


def test_catalogue_is_word_bounded_split_filtered_and_has_quiet_regions(corpus: Corpus) -> None:
    cat = corpus.catalogue()
    assert {c.meeting for v in cat.clips.values() for c in v} == {"MT001a"}
    assert len(cat.clips) == 4
    clip = next(iter(cat.clips.values()))[0]
    assert {round(c.duration_s, 3) for v in cat.clips.values() for c in v} == {WORD_S, TURN_S}
    assert min(clip.pre_room, clip.post_room) >= 0.3 * SAMPLE_RATE
    assert cat.quiet[("ami", "MT001a")].intervals


@pytest.mark.parametrize("pattern", PATTERNS)
def test_pattern_invariants(corpus: Corpus, pattern: str) -> None:
    manifest = _manifest(corpus, pattern)
    labels = [s["label"] for s in manifest["speakers"]]
    keys = [s["speaker_key"] for s in manifest["speakers"]]
    assert len(set(labels)) == len(set(keys)) == 4
    assert {p["label"] for p in manifest["placements"]} == set(labels)
    _assert_edges_clear(manifest, lambda m: _words_of(corpus, m), lambda m: _segments_of(corpus, m))
    last = max(p["offset"] + p["n_samples"] + p["post"] for p in manifest["placements"])
    assert manifest["total_samples"] > last


def test_round_robin_order(corpus: Corpus) -> None:
    manifest = _manifest(corpus, "round_robin", turns_per_speaker=3)
    seq = [p["label"] for p in manifest["placements"]]
    assert seq == [f"S0{i}" for i in (1, 2, 3, 4)] * 3


def test_random_turns_never_repeat_adjacent_when_avoidable(corpus: Corpus) -> None:
    seq = [p["label"] for p in _manifest(corpus, "random_turns", turns_per_speaker=3)["placements"]]
    assert len(seq) == 12
    assert all(a != b for a, b in zip(seq, seq[1:], strict=False))


def test_return_after_gap_keeps_the_gap(corpus: Corpus) -> None:
    manifest = _manifest(corpus, "return_after_gap", return_gap_s=12.0)
    assert manifest["stats"]["return_gaps_s"]
    assert min(manifest["stats"]["return_gaps_s"]) >= 12.0


def test_interjections_are_whole_short_clips(corpus: Corpus) -> None:
    placements = _manifest(corpus, "interjections", seed=5)["placements"]
    short = [p for p in placements if p["n_samples"] <= SAMPLE_RATE]
    assert len(short) >= 4
    assert all(abs(p["n_samples"] - WORD_S * SAMPLE_RATE) <= 1 for p in short)  # never truncated


def test_interjecting_without_a_short_clip_fails_instead_of_cutting_a_word(tmp_path: Path) -> None:
    cat = clips_mod.Catalogue(
        clips={
            f"ami:S{i}": [
                clips_mod.Clip("ami", "M", f"S{i}", "x.wav", "0" * 64, 16000 * j, 48000, 4800, 4800)
                for j in range(5)
            ]
            for i in range(3)
        }
    )
    params = ComposeParams("interjections", 3, 1, min_clips=1)
    with pytest.raises(ValueError, match="short enough"):
        compose(cat.clips, params, MODEL)


def test_long_monologue_run(corpus: Corpus) -> None:
    placements = _manifest(corpus, "long_monologue", monologue_s=15.0)["placements"]
    start = prev = None
    best = 0.0
    for p in placements:
        if p["label"] != prev:
            start = p["offset"]
        prev = p["label"]
        best = max(best, (p["offset"] + p["n_samples"] - start) / SAMPLE_RATE)
    assert best >= 15.0


def test_too_many_speakers_is_an_error_not_a_silent_cap(corpus: Corpus) -> None:
    with pytest.raises(ValueError, match="only 4 are eligible"):
        _manifest(corpus, "round_robin", n=5)
    manifest = _manifest(corpus, "round_robin", n=8, source="ami")
    assert len({s["speaker_key"] for s in manifest["speakers"]}) == 8


def test_manifest_reproduces_audio_bit_for_bit(corpus: Corpus, tmp_path: Path) -> None:
    manifest = _manifest(corpus, "random_turns")
    manifest.update(render(manifest, corpus.root, tmp_path / "a"))
    again = render(json.loads(json.dumps(manifest)), corpus.root, tmp_path / "b", hash_sources=True)
    assert again["audio_sha256"] == manifest["audio_sha256"]
    assert again["rttm_sha256"] == manifest["rttm_sha256"]
    other = _manifest(corpus, "random_turns", seed=99)
    assert render(other, corpus.root, tmp_path / "c")["audio_sha256"] != manifest["audio_sha256"]


def test_same_seed_gives_same_manifest(corpus: Corpus) -> None:
    first, second = _manifest(corpus, "random_turns"), _manifest(corpus, "random_turns")
    assert first == second
    assert first["placements"], "an empty plan would make the equality vacuous"


def test_rendered_audio_carries_each_labelled_speakers_voice(corpus: Corpus) -> None:
    manifest = _manifest(corpus, "round_robin")
    audio = render_samples(manifest, corpus.root)
    assert len(manifest["placements"]) == 8
    key_of = {s["label"]: s["speaker_key"] for s in manifest["speakers"]}
    for p in manifest["placements"]:
        seg = audio[p["offset"] : p["offset"] + p["n_samples"]]
        peak_hz = np.argmax(np.abs(np.fft.rfft(seg))) * SAMPLE_RATE / len(seg)
        assert abs(peak_hz - _freq(key_of[p["label"]].split(":")[1])) < 10.0


def test_rttm_matches_placement_cores_to_the_sample(corpus: Corpus) -> None:
    manifest = _manifest(corpus, "round_robin")
    lines = rttm_text(manifest).splitlines()
    placements = sorted(manifest["placements"], key=lambda q: (q["offset"], q["label"]))
    assert len(lines) == len(placements) > 0
    for line, p in zip(lines, placements, strict=True):
        f = line.split()
        assert abs(float(f[3]) - p["offset"] / SAMPLE_RATE) < 1e-6
        assert abs(float(f[4]) - p["n_samples"] / SAMPLE_RATE) < 1e-6
        assert f[7] == p["label"]


def test_render_refuses_changed_source(corpus: Corpus, tmp_path: Path) -> None:
    manifest = _manifest(corpus, "round_robin")
    manifest["placements"][0]["source_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="sha256"):
        render(manifest, corpus.root, tmp_path)


def test_bed_runs_under_the_whole_file_and_is_never_silent(corpus: Corpus) -> None:
    manifest = _manifest(corpus, "random_turns", turns_per_speaker=3)
    audio = render_samples(manifest, corpus.root)
    win = SAMPLE_RATE // 10
    n = len(audio) // win * win
    rms_db = 10 * np.log10(np.mean(audio[:n].reshape(-1, win) ** 2, axis=1) + 1e-20)
    assert len(rms_db) > 100
    assert rms_db.min() > -75.0, f"silent stretch at {rms_db.argmin() * 0.1:.1f} s"
    segs = manifest["bed"]
    assert segs[0]["offset"] == 0 and segs[-1]["offset"] + segs[-1]["n_samples"] >= len(audio)
    assert all(
        a["offset"] + a["n_samples"] > b["offset"] for a, b in zip(segs, segs[1:], strict=False)
    )


def test_turn_offsets_follow_the_measured_distribution(corpus: Corpus) -> None:
    manifest = _manifest(corpus, "random_turns", turns_per_speaker=60, seed=11)
    placements = manifest["placements"]
    fto = [
        (b["offset"] - (a["offset"] + a["n_samples"])) / SAMPLE_RATE
        for a, b in zip(placements, placements[1:], strict=False)
        if a["label"] != b["label"]
    ]
    assert len(fto) > 150
    # The only intended difference from the measured table: an overlap is capped at half of
    # the shorter clip (2.9 s synthetic clips), so cap the measured sample the same way.
    cap = -TURN_S / 2
    measured = [max(x, cap) for x in MODEL.fto_s]
    assert ks_2samp(fto, measured).pvalue > 0.01
    assert any(x < 0 for x in fto) and any(x > 0 for x in fto)


def test_rttm_overlaps_are_what_the_render_contains(corpus: Corpus) -> None:
    manifest = _manifest(
        corpus, "round_robin", turns_per_speaker=3, overlap_s=1.0, overlap_every=2, seed=5
    )
    audio = render_samples(manifest, corpus.root)
    key_of = {s["label"]: _freq(s["speaker_key"].split(":")[1]) for s in manifest["speakers"]}
    rows = [
        (f[7], round(float(f[3]) * SAMPLE_RATE), round((float(f[3]) + float(f[4])) * SAMPLE_RATE))
        for f in (line.split() for line in rttm_text(manifest).splitlines())
    ]
    overlaps = [
        (max(a[1], b[1]), min(a[2], b[2]), a[0], b[0])
        for i, a in enumerate(rows)
        for b in rows[i + 1 :]
        if min(a[2], b[2]) - max(a[1], b[1]) > SAMPLE_RATE // 10
    ]
    assert overlaps
    flagged = sum(p["overlap_prev"] for p in manifest["placements"])
    assert flagged >= len(overlaps) >= 1

    def tone_level(x: np.ndarray, hz: float) -> float:
        t = np.arange(len(x)) / SAMPLE_RATE
        return float(abs(np.mean(x * np.exp(-2j * np.pi * hz * t))) * 2)

    for s, e, la, lb in overlaps:
        mid = audio[s + 1000 : e - 1000]
        assert tone_level(mid, key_of[la]) > 0.05 and tone_level(mid, key_of[lb]) > 0.05
    first_label, off, end = rows[0][0], rows[0][1], rows[0][2]
    solo = audio[off + 2000 : min(end, overlaps[0][0]) - 2000]
    other = [hz for lab, hz in key_of.items() if lab != first_label][0]
    assert tone_level(solo, key_of[first_label]) > 0.05
    assert tone_level(solo, other) < 0.01


def test_gains_reach_the_target_loudness_with_real_ebur128(corpus: Corpus) -> None:
    ffmpeg_dir = os.environ.get("OT_FFMPEG_DIR", "/opt/ffmpeg-9.1")
    if not (Path(ffmpeg_dir) / "bin" / "ffmpeg").exists():
        pytest.skip(f"pinned FFmpeg tree not available at {ffmpeg_dir} (set OT_FFMPEG_DIR)")
    rules = BuildRules(corpus.root, ("ami:test",), target_lufs=-23.0)
    params = ComposeParams("round_robin", 4, 3, min_clips=1)
    measure = ffmpeg_loudness(Path(ffmpeg_dir))
    manifest = plan_manifest("lufs", params, corpus.catalogue(), MODEL, measure, rules)
    assert manifest["placements"]
    from speaker_stitch.audio import read_samples

    for p in manifest["placements"]:
        x = read_samples(
            corpus.root / p["audio_rel"],
            p["src_start"] - p["pre"],
            p["pre"] + p["n_samples"] + p["post"],
        ) * 10 ** (p["gain_db"] / 20)
        lufs = measure(x)
        assert lufs is not None and abs(lufs - (-23.0)) < 0.2


# ---- committed manifests against the real references (dataset must be mounted) ----

_real = pytest.mark.skipif(
    not (REAL_ROOT / "MANIFEST.tsv").exists(), reason="speech corpora not mounted"
)


def _committed() -> list[Path]:
    return sorted(MANIFEST_DIR.glob("*.manifest.json"))


def test_standard_set_is_committed() -> None:
    assert {p.name for p in _committed()} == {f"{n}.manifest.json" for n, *_ in STANDARD_SET}


@_real
def test_real_catalogue_rooms_are_free_of_every_speakers_words() -> None:
    cat = clips_mod.load_catalogue(REAL_ROOT, [clips_mod.Source.parse("ami:test")])
    assert sum(len(v) for v in cat.clips.values()) > 100
    by_meeting: dict[str, list[tuple[float, float]]] = {}
    for clip in (c for v in cat.clips.values() for c in v):
        if clip.meeting not in by_meeting:
            turns = clips_mod.read_reference(
                REAL_ROOT / "ami" / "references" / f"{clip.meeting}.rttm"
            )
            words = load_words("ami", clip.meeting, turns)
            by_meeting[clip.meeting] = sorted(w for ws in words.values() for w in ws)
        lo = (clip.start - clip.pre_room) / SAMPLE_RATE
        hi = (clip.start + clip.n_samples + clip.post_room) / SAMPLE_RATE
        core = (clip.start / SAMPLE_RATE, (clip.start + clip.n_samples) / SAMPLE_RATE)
        for ws, we in by_meeting[clip.meeting]:
            if we > lo + 1e-6 and ws < hi - 1e-6:
                assert ws >= core[0] - 1e-4 and we <= core[1] + 1e-4, f"word {ws}-{we} in room"


@_real
@pytest.mark.parametrize("path", _committed(), ids=lambda p: p.stem)
def test_committed_manifest_cuts_avoid_words_and_other_speakers(path: Path) -> None:
    manifest = json.loads(path.read_text())
    n = manifest["compose"]["n_speakers"]
    keys = [s["speaker_key"] for s in manifest["speakers"]]
    assert len(keys) == len(set(keys)) == n
    ds_of = {p["meeting"]: p["dataset"] for p in manifest["placements"]}
    segs: dict[str, list[tuple[float, float, str]]] = {}
    words: dict[str, list[tuple[float, float, str]]] = {}

    def segments_of(meeting: str):
        if meeting not in segs:
            segs[meeting] = clips_mod.read_reference(
                REAL_ROOT / ds_of[meeting] / "references" / f"{meeting}.rttm"
            )
        return segs[meeting]

    def words_of(meeting: str):
        if meeting not in words:
            by = load_words(ds_of[meeting], meeting, segments_of(meeting))
            words[meeting] = [(s, e, spk) for spk, ws in by.items() for s, e in ws]
        return words[meeting]

    _assert_edges_clear(manifest, words_of, segments_of)
    known = {
        r["audio_path"]: r["sha256"]
        for r in csv.DictReader((REAL_ROOT / "MANIFEST.tsv").open(), delimiter="\t")
    }
    assert all(
        known[r["audio_rel"]] == r["source_sha256"]
        for r in manifest["placements"] + manifest["bed"]
    )


@_real
def test_smallest_committed_manifest_rerenders_to_the_recorded_sha(tmp_path: Path) -> None:
    path = min(_committed(), key=lambda p: p.stat().st_size)
    manifest = json.loads(path.read_text())
    got = render(manifest, REAL_ROOT, tmp_path)
    assert got["audio_sha256"] == manifest["audio_sha256"]
    assert got["rttm_sha256"] == manifest["rttm_sha256"]
