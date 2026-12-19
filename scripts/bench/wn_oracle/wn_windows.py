"""The VAD windows faster-whisper's batched pipeline decodes, and how oracle sets pick from them.

Both engines must decode identical windows (survey section 8), so the windows come from
faster-whisper 1.2.1 itself: Silero VAD (`get_speech_timestamps`), then `collect_chunks` to at
most 30 s. A window's audio is the concatenation of `audio[a:b]` over its sample ranges; the
ranges are read off `collect_chunks` applied to the sample indices, so they reproduce its output
exactly. This module supersedes `tools/engine-spikes/whisper-native/py/fw_windows.py` (deleted
with the spike at N1).

`pick_evenly` is pure and importable without faster-whisper; everything that decodes or runs the
VAD imports faster-whisper lazily.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    import numpy as np
    from faster_whisper.vad import VadOptions

SR = 16000
CHUNK_LENGTH = 30


def vad_options(override: dict[str, Any] | None = None) -> VadOptions:
    """The batched pipeline's VAD options (`transcribe.py`: 30 s windows, 160 ms silences)."""
    from faster_whisper.vad import VadOptions

    return VadOptions(
        **{
            'max_speech_duration_s': CHUNK_LENGTH,
            'min_silence_duration_ms': 160,
            **(override or {}),
        }
    )


def window_ranges(n_samples: int, speech: list[dict]) -> tuple[list[list[list[int]]], list[dict]]:
    """Source sample ranges of each window `collect_chunks` builds over ``n_samples``."""
    import numpy as np
    from faster_whisper.vad import collect_chunks

    index = np.arange(n_samples, dtype=np.float64)
    chunks, meta = collect_chunks(index, speech, sampling_rate=SR, max_duration=CHUNK_LENGTH)
    out = []
    for chunk in chunks:
        ranges: list[list[int]] = []
        for v in chunk.astype(np.int64).tolist():
            if ranges and ranges[-1][1] == v:
                ranges[-1][1] = v + 1
            else:
                ranges.append([v, v + 1])
        out.append(ranges)
    return out, meta


def decode_and_window(
    audio_path: Path,
    vad_override: dict[str, Any] | None = None,
    speech: list[dict] | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Decode ``audio_path`` as faster-whisper does and window it.

    Returns ``audio`` (float32 at 16 kHz), ``options`` (the VadOptions as a dict), ``speech``
    (sample chunks), ``ranges`` and ``meta`` (``offset`` and ``duration`` of each window).
    ``speech`` replaces the Silero pass (chunks from ``wn_regions``); ``options`` then records
    what made them.
    """
    from faster_whisper.audio import decode_audio
    from faster_whisper.vad import get_speech_timestamps

    audio = decode_audio(str(audio_path), sampling_rate=SR)
    if speech is None:
        vad = vad_options(vad_override)
        speech = get_speech_timestamps(audio, vad)
        options = vars(vad)
    ranges, meta = window_ranges(audio.shape[0], speech)
    return {
        'audio': audio,
        'options': dict(options or {}),
        'speech': speech,
        'ranges': ranges,
        'meta': meta,
    }


def pick_evenly(count: int, k: int, skip: frozenset[int] = frozenset()) -> list[int]:
    """``k`` indices spread evenly over ``range(count)``, none in ``skip``, ascending.

    Deterministic and independent of any RNG, so the manifest regenerates identically. Indices
    in ``skip`` are passed over by moving to the next free one; asking for more than are free
    returns every free index.
    """
    free = [i for i in range(count) if i not in skip]
    if k >= len(free):
        return free
    if k <= 0:
        return []
    return [free[(2 * j + 1) * len(free) // (2 * k)] for j in range(k)]


def source_audio_path(record: dict[str, Any], roots: dict[str, Path]) -> Path:
    """Where a manifest source's audio lives: ``roots[record['root']] / record['audio']``."""
    try:
        root = roots[record['root']]
    except KeyError as exc:
        raise SystemExit(f'no --{record["root"]} directory given for source {record}') from exc
    return cast(Path, root / record['audio'])


def window_audio(audio: Any, ranges: list[list[int]]) -> np.ndarray:
    """The window's float32 audio: the concatenation of ``audio[a:b]`` over its ranges."""
    import numpy as np

    return np.concatenate([audio[a:b] for a, b in ranges]).astype(np.float32)
