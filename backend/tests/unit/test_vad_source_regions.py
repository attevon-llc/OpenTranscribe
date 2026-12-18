"""Speech regions from the diarization segmentation (scripts/bench/vad_source/, plan section 3).

CPU only and model-free: the activity tensors are built by hand, so no audio is read. The
tests that ran faster-whisper's own ``get_speech_timestamps`` over them were removed with the
backend's faster-whisper pin (the oracle is the pinned v0.7.0 image, not the backend venv).
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPTS = _REPO / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from vad_source import activity
from vad_source import build
from vad_source import inputs
from vad_source import metrics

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
