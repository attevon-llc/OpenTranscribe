"""Speech regions from the diarization segmentation (scripts/vad_source/, plan section 3).

CPU only and model-free: the activity tensors are built by hand and faster-whisper's own
``get_speech_timestamps`` runs over them with its Silero model replaced, so no audio is read.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPTS = _REPO / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from vad_source import activity
from vad_source import build
from vad_source import inputs
from vad_source import metrics
from vad_source import packing
from vad_source import regions
from vad_source import study

STEP = activity.FRAME_STEP_S
DURATION = activity.FRAME_DURATION_S
SR = activity.SR


def _chunk(active_frames: range | list[int], speaker: int = 0) -> np.ndarray:
    seg = np.zeros((1, 589, 3), dtype=np.uint8)
    seg[0, list(active_frames), speaker] = 1
    return seg


def _continuous(seconds: float, gaps: tuple[tuple[float, float], ...] = ()) -> activity.Activity:
    """Count and share tracks with speech from 0 to ``seconds`` except the (start, end) ``gaps``."""
    frames = int(seconds / STEP)
    times = activity.frame_start_s(np.arange(frames))
    speech = np.ones(frames, dtype=bool)
    for a, b in gaps:
        speech &= ~((times >= a) & (times < b))
    return activity.Activity(count=speech.astype(np.int64), share=speech.astype(np.float64))


def test_one_active_frame_is_one_region_at_the_middle_of_that_frame() -> None:
    track = activity.aggregate(_chunk([100]), np.array([0.0]))
    (region,) = activity.frame_runs(track.count >= 1)
    # speakrs times a frame by its middle (src/segment.rs frame_middle), not by f * step.
    assert region[0] == pytest.approx(100 * STEP + 0.5 * DURATION, abs=1e-9)
    assert region[1] - region[0] == pytest.approx(STEP, abs=1e-9)


def test_a_later_chunk_starts_at_the_frame_nearest_its_start_time() -> None:
    track = activity.aggregate(_chunk([10]), np.array([5.0]))
    frame = int(np.flatnonzero(track.count)[0])
    assert frame == round(5.0 / STEP) + 10
    (region,) = activity.frame_runs(track.count >= 1)
    assert region[0] == pytest.approx(frame * STEP + 0.5 * DURATION, abs=1e-9)


def test_a1_is_the_diarizations_rounded_speaker_count_at_least_one() -> None:
    # Three chunks cover frames 0..588 at starts 0, 1, 2 s (frame offsets 0, 59, 119). On the
    # frames all three cover (119..588) the mean count is 1/3, 2/3, 1 and 2 per case below.
    seg = np.zeros((3, 589, 3), dtype=np.uint8)
    seg[0, 130, 0] = 1  # one of three chunks -> mean 1/3 -> 0
    seg[0, 140, 0] = seg[1, 140 - 59, 0] = 1  # two of three -> 2/3 -> 1
    seg[0, 150, 0] = seg[1, 150 - 59, 0] = seg[2, 150 - 119, 0] = 1  # all three -> 1
    seg[0, 160, :2] = 1  # overlap in one chunk of three -> 2/3 -> 1
    seg[0, 170, 0] = 1  # one of three
    seg[1, 170 - 59, 0] = 1  # two of three ...
    seg[2, 170 - 119, 0] = 1  # ... three -> 1
    track = activity.aggregate(seg, np.array([0.0, 1.0, 2.0]))
    assert [int(track.count[f]) for f in (130, 140, 150, 160, 170)] == [0, 1, 1, 1, 1]
    assert [float(track.share[f]) for f in (130, 140)] == pytest.approx([1 / 3, 2 / 3])
    np.testing.assert_array_equal(build.track_of(track, "count"), (track.count >= 1).astype(float))


def test_a_mean_of_exactly_one_half_rounds_to_even_so_it_is_not_speech() -> None:
    seg = np.zeros((2, 589, 3), dtype=np.uint8)
    seg[0, 100, 0] = 1  # chunks start at frame 0 and 59: frame 100 is covered by both
    track = activity.aggregate(seg, np.array([0.0, 1.0]))
    assert track.count[100] == 0
    assert track.share[100] == pytest.approx(0.5)


def _vad(**kw):
    from faster_whisper.vad import VadOptions

    return VadOptions(**kw)


def test_faster_whispers_region_rules_run_over_the_activity_track() -> None:
    # Two 2 s bursts with a 1 s gap, 10 s file: min silence 160 ms keeps them apart, 2000 ms joins
    # them, and pad 400 ms extends each side by 12800 samples.
    track = _continuous(10.0, gaps=((0.0, 3.0), (5.0, 6.0), (8.0, 10.0)))
    n = 10 * SR
    apart = activity.speech_chunks(
        track.count.astype(float),
        n,
        _vad(threshold=0.5, neg_threshold=0.5, min_silence_duration_ms=160, speech_pad_ms=0),
    )
    joined = activity.speech_chunks(
        track.count.astype(float),
        n,
        _vad(threshold=0.5, neg_threshold=0.5, min_silence_duration_ms=2000, speech_pad_ms=0),
    )
    assert len(apart) == 2
    assert len(joined) == 1
    assert apart[0]["start"] == pytest.approx(3.0 * SR, abs=2 * activity.WINDOW_SAMPLES)
    assert apart[0]["end"] == pytest.approx(5.0 * SR, abs=2 * activity.WINDOW_SAMPLES)
    padded = activity.speech_chunks(
        track.count.astype(float),
        n,
        _vad(threshold=0.5, neg_threshold=0.5, min_silence_duration_ms=160, speech_pad_ms=400),
    )
    assert padded[0]["start"] == apart[0]["start"] - 6400


@pytest.mark.parametrize("split", ["fw", "wx"])
def test_a_70_second_region_becomes_windows_of_at_most_30_seconds(split: str) -> None:
    track = _continuous(70.0, gaps=((20.0, 20.4),))
    n = 71 * SR
    arm = build.Arm("t", "count", split=split)
    chunks = build.arm_chunks(track, n, arm)
    ranges, meta = packing.windows_of(n, chunks)
    assert len(chunks) >= 3
    assert max(m["duration"] for m in meta) <= build.CHUNK_S
    covered = metrics.merge(packing.ranges_seconds(ranges))
    assert metrics.length(covered) == pytest.approx(70.0, abs=1.5)


def test_without_a_split_rule_the_region_is_one_window_over_the_limit() -> None:
    # The control the rules above answer to: faster-whisper with no max_speech_duration_s.
    track = _continuous(70.0)
    n = 71 * SR
    chunks = activity.speech_chunks(
        track.count.astype(float), n, _vad(threshold=0.5, neg_threshold=0.5)
    )
    _, meta = packing.windows_of(n, chunks)
    assert max(m["duration"] for m in meta) > 60


def test_the_whisperx_cut_sits_at_the_minimum_score_in_the_second_half() -> None:
    n = 40 * SR
    score = np.ones(n // activity.WINDOW_SAMPLES + 1)
    dip = int(22.0 * SR) // activity.WINDOW_SAMPLES
    score[dip] = 0.1
    early = int(5.0 * SR) // activity.WINDOW_SAMPLES  # lower, but in the first half: ignored
    score[early] = 0.0
    out = build.split_whisperx([{"start": 0, "end": 40 * SR}], score)
    assert out[0] == {"start": 0, "end": dip * activity.WINDOW_SAMPLES}
    assert out[1]["start"] == dip * activity.WINDOW_SAMPLES
    assert out[-1]["end"] == 40 * SR
    assert all(c["end"] - c["start"] <= 30 * SR for c in out)


def test_the_study_arms_cover_a1_a2_and_the_a3_sweep() -> None:
    names = [a.name for a in build.study_arms()]
    assert names[:2] == ["A1", "A2"]
    assert len(names) == 2 + 4 * 3
    assert len(set(names)) == len(names)


def test_a2_uses_whisperxs_hysteresis_and_a1_has_none() -> None:
    a1, a2 = build.vad_options(build.Arm("a", "count")), build.vad_options(build.Arm("b", "share"))
    assert (a1.threshold, a1.neg_threshold) == (0.5, 0.5)
    assert (a2.threshold, a2.neg_threshold) == (0.5, 0.363)


def test_detection_counts_missed_and_false_alarm_seconds_inside_the_region() -> None:
    reference = [(0.0, 4.0), (10.0, 12.0)]
    windows = [(2.0, 6.0), (11.0, 30.0)]
    d = metrics.detection(reference, windows, (0.0, 20.0))
    assert d["reference_speech_s"] == 6.0
    assert d["covered_s"] == 4.0 + 9.0
    assert d["miss_s"] == pytest.approx(2.0 + 1.0)  # [0,2) and [10,11)
    assert d["false_alarm_s"] == pytest.approx(2.0 + 8.0)  # [4,6) and [12,20)


def test_missed_words_are_those_whose_midpoint_is_outside_every_window() -> None:
    assert metrics.missed_words([1.0, 5.0, 9.0, 9.99, 10.0], [(0.0, 2.0), (8.0, 10.0)]) == 2
    assert metrics.missed_words([1.0], []) == 1


# -- the oracle side: regions in, windows out -------------------------------------------------


def _recording(tmp_path: Path, track: activity.Activity, n_samples: int) -> inputs.RecordingInput:
    dump = tmp_path / "dump" / "REC"
    dump.mkdir(parents=True)
    (dump / inputs.PCM_FILE).write_bytes(b"\0\0" * n_samples)
    template = {
        "prompt": [50258, 50259, 50360, 50364],
        "suppress_tokens": [1, 2],
        "model": "turbo",
        "language": "en",
        "windows": [],
    }
    return inputs.RecordingInput(
        dataset="ami",
        recording_id="REC",
        audio_sha256="ab" * 32,
        n_samples=n_samples,
        activity=track,
        region=(0.0, n_samples / SR),
        turns=[(0.0, 70.0)],
        word_intervals=[(1.0, 2.0)],
        word_midpoints=[1.5],
        template=template,
        dump_dir=dump,
    )


def test_written_windows_are_what_the_whisper_side_and_the_oracle_read(tmp_path: Path) -> None:
    n = 71 * SR
    rec = _recording(tmp_path, _continuous(70.0, gaps=((20.0, 20.4),)), n)
    out = tmp_path / "arms"
    count = regions.write_arm(rec, "A1/fw", out)
    arm = out / "A1-fw"
    doc = json.loads((arm / "windows" / "REC" / "windows.json").read_text())
    assert doc["schema"] == "ot-wn-file-windows/v1" and doc["samples"] == n
    assert len(doc["windows"]) == count >= 3
    assert all(w["duration"] <= 30 for w in doc["windows"])
    assert (arm / "windows" / "REC" / "audio.s16").stat().st_size == 2 * n  # a link to the dump
    # wn_hyp_files maps the pipeline's one segment per window back onto these entries.
    hyp = packing.wn_module("wn_hyp_files")
    segments = [(int(w["offset"] * 100), [i]) for i, w in enumerate(doc["windows"])]
    assert hyp.tokens_by_window(segments, doc["windows"]) == [[i] for i in range(count)]
    regions_doc = json.loads((arm / "regions.json").read_text())
    assert regions_doc["schema"] == "ot-speech-regions/v1"
    assert (
        regions_doc["vad"]["source"] == "segmentation"
        and regions_doc["vad"]["neg_threshold"] == 0.5
    )
    chunks = regions_doc["recordings"]["REC"]["chunks"]
    ranges, _ = packing.windows_of(n, chunks)
    assert ranges == [w["ranges"] for w in doc["windows"]]  # the windows are the chunks, packed


def test_the_whisperx_arm_serialises_without_an_infinite_limit(tmp_path: Path) -> None:
    rec = _recording(tmp_path, _continuous(70.0), 71 * SR)
    regions.write_arm(rec, "A2/wx", tmp_path)
    text = (tmp_path / "A2-wx" / "regions.json").read_text()
    assert "Infinity" not in text
    assert json.loads(text)["vad"]["max_speech_duration_s"] is None


def test_the_study_scores_every_arm_and_the_windows_it_wrote_are_the_ones_it_scored(
    tmp_path: Path,
) -> None:
    rec = _recording(tmp_path, _continuous(70.0, gaps=((20.0, 20.4),)), 71 * SR)
    doc = study.run([rec], controls=False)
    assert set(doc["arms"]) == {"A0'-dump", *study.RAW, *(a.name for a in build.all_arms())}
    raw = doc["arms"]["A1-raw"]["aggregate"]  # the activity itself, before any region rule
    assert raw["detection_miss"]["value"] == pytest.approx(0.0, abs=0.01)
    assert raw["decoded_s"]["value"] == pytest.approx(70.0 - 0.4, abs=0.1)
    arm = doc["arms"]["A1/fw"]["aggregate"]
    assert arm["detection_miss"]["value"] == pytest.approx(0.0, abs=0.01)
    assert arm["longest_window_s"]["value"] <= 30
    assert arm["windows"]["value"] == len(study.windows_for(rec, "A1/fw")[1])
