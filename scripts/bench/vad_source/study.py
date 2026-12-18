"""The offline region study: every arm over every recording, scored against reference speech.

An arm is a way to make speech regions: the control Silero arms (A0 the app's options, A0'
the batched pipeline's defaults, A0' also read back from the baseline-3 window dump) and the
segmentation arms of ``build``. Each yields windows; the numbers below are computed from the
windows' source ranges and the reference, with no audio and no decoder.
"""

from __future__ import annotations

from typing import Any, cast

from parity import report

from vad_source import activity, build, inputs, metrics, packing, silero

SYSTEM_PREFIX = 'sx2-region-study'


def _row(rec: inputs.RecordingInput, windows: list[metrics.Interval], meta: list[dict]) -> dict:
    det = metrics.detection(rec.turns, windows, rec.region)
    return {
        **det,
        'windows': len(meta),
        'decoded_s': float(sum(m['duration'] for m in meta)),
        'longest_window_s': float(max((m['duration'] for m in meta), default=0.0)),
        'region_s': rec.region[1] - rec.region[0],
        'ref_words': len(rec.word_midpoints),
        'missed_words': metrics.missed_words(rec.word_midpoints, windows),
    }


def _rate(num: float, den: float) -> float | None:
    return num / den if den else None


def summarize(rows: list[dict]) -> dict[str, Any]:
    """Pooled metrics over ``rows``: counts add, rates are ratios of the sums."""
    total = {k: sum(r[k] for r in rows) for k in rows[0] if k != 'longest_window_s'}
    longest = max(r['longest_window_s'] for r in rows)
    words, speech = int(total['ref_words']), int(round(total['reference_speech_s']))
    return {
        'missed_speech_words': report.metric(_rate(total['missed_words'], words), words),
        'detection_miss': report.metric(
            _rate(total['miss_s'], total['reference_speech_s']), speech
        ),
        'false_alarm': report.metric(
            _rate(total['false_alarm_s'], total['reference_speech_s']), speech
        ),
        'decoded_over_audio': report.metric(
            _rate(total['decoded_s'], total['region_s']), int(total['windows'])
        ),
        'windows': report.metric(total['windows'], int(total['windows'])),
        'decoded_s': report.metric(total['decoded_s'], int(total['windows'])),
        'longest_window_s': report.metric(longest, int(total['windows'])),
    }


def _document(name: str, recs: list[inputs.RecordingInput], rows: list[dict]) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        report.score_document(
            'vad_regions',
            f'{SYSTEM_PREFIX}:{name}',
            aggregate=summarize(rows),
            recordings={
                r.recording_id: summarize([row]) for r, row in zip(recs, rows, strict=True)
            },
            regions={r.recording_id: r.region for r in recs},
        ),
    )


CONTROLS = {'A0': silero.A0_OPTIONS, "A0'": silero.A0P_OPTIONS}


RAW = {'A1-raw': 'count', 'A2-raw': 'share'}


def arm_names() -> list[str]:
    """Every arm the lane can produce: the two Silero controls, then the segmentation arms."""
    return [*CONTROLS, *(a.name for a in build.all_arms())]


def chunks_for(rec: inputs.RecordingInput, name: str) -> list[dict[str, int]]:
    """Speech chunks (sample ranges, before packing) of arm ``name`` over one recording."""
    if name in CONTROLS:
        audio = silero.read_pcm(rec.dump_dir / inputs.PCM_FILE)
        return cast(list[dict[str, int]], silero.speech_chunks(audio, CONTROLS[name]))
    return cast(
        list[dict[str, int]], build.arm_chunks(rec.activity, rec.n_samples, build.arm_named(name))
    )


def windows_for(rec: inputs.RecordingInput, name: str):
    """``(ranges, meta)`` of arm ``name``: its chunks packed by faster-whisper's ``collect_chunks``."""
    return packing.windows_of(rec.n_samples, chunks_for(rec, name))


Seconds = tuple[list[metrics.Interval], list[dict]]


def _seconds(windows: tuple[list[list[list[int]]], list[dict]]) -> Seconds:
    ranges, meta = windows
    return packing.ranges_seconds(ranges), meta


def raw_activity(rec: inputs.RecordingInput, detector: str) -> Seconds:
    """The detector's own speech runs (frame_runs), with no padding, merging or packing.

    ``count``: the rounded speaker count is at least one, diarization's own rule; ``share``: at
    least half of the covering chunks have a speaker active. This is what the diarization already
    knows before any region rule is applied.
    """
    runs = activity.frame_runs(build.track_of(rec.activity, detector) >= 0.5)
    return runs, [{'duration': b - a} for a, b in runs]


def dump_windows(rec: inputs.RecordingInput):
    """``(ranges, meta)`` exactly as the baseline-3 dump holds them (the A0' on disk)."""
    windows = rec.template['windows']
    return [w['ranges'] for w in windows], [
        {'offset': w['offset'], 'duration': w['duration']} for w in windows
    ]


def run(recs: list[inputs.RecordingInput], *, controls: bool = True) -> dict[str, Any]:
    """Every arm's score document, plus whether the Silero path reproduced the dump."""
    arms: dict[str, Any] = {
        "A0'-dump": _document("A0'-dump", recs, [_row(r, *_seconds(dump_windows(r))) for r in recs])
    }
    for name, detector in RAW.items():
        arms[name] = _document(name, recs, [_row(r, *raw_activity(r, detector)) for r in recs])
    reproduced: dict[str, bool] = {}
    for name in arm_names():
        if name in CONTROLS and not controls:
            continue
        windows = [windows_for(r, name) for r in recs]
        if name == "A0'":
            reproduced = {
                r.recording_id: ranges == dump_windows(r)[0]
                for r, (ranges, _) in zip(recs, windows, strict=True)
            }
        arms[name] = _document(
            name, recs, [_row(r, *_seconds(w)) for r, w in zip(recs, windows, strict=True)]
        )
    return {
        'schema': 'ot-sx2-region-study/v1',
        'recordings': [r.recording_id for r in recs],
        'silero_reproduces_dump': reproduced,
        'arms': arms,
    }
