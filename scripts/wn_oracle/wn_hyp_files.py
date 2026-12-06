"""The files a whole-file hypothesis run writes beside its ``ot-parity-hyp/v1`` documents.

Both engines write the same layout under one ``--out`` directory, so one reader and one scorer
call take either side:

    <out>/<system>/<recording>.json        hypotheses: the ONLY directory the scorer reads
    <out>/timing.<system>.json             {system, files: [{recording_id, audio_s, wall_s}]}
    <out>/tokens.<system>.json             {system, recordings: {<id>: [[token, ...] per window]}}
    <out>/windows/<recording>/windows.json the faster-whisper windows (``ot-wn-file-windows/v1``)
    <out>/windows/<recording>/audio.s16    and the decoded audio they index, s16 little-endian

``faster-whisper hyp`` writes the window dumps; ``ot-whisper-bench transcribe --windows
<out>/windows`` decodes exactly those windows with the dumped prompt and suppression ids (WN plan
sections 3.4 and 5.6). The timing and token files merge by recording, so a corpus decoded in
several calls (one per audio root) still ends with one file per system.

Standard library only (the PCM helper imports numpy lazily), so the unit tests need no model.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

WINDOWS_SCHEMA = 'ot-wn-file-windows/v1'
SAMPLE_RATE = 16000


def file_windows_doc(
    *,
    recording_id: str,
    audio_sha256: str | None,
    samples: int,
    prompt: Sequence[int],
    suppress_tokens: Iterable[int],
    vad: Mapping[str, Any],
    meta: Sequence[Mapping[str, float]],
    ranges: Sequence[Sequence[Sequence[int]]],
    model: str,
    language: str,
) -> dict[str, Any]:
    """``windows.json`` of one recording: what ``transcribe`` needs to decode its windows."""
    return {
        'schema': WINDOWS_SCHEMA,
        'recording_id': recording_id,
        'audio_sha256': audio_sha256,
        'sample_rate': SAMPLE_RATE,
        'samples': int(samples),
        'pcm': 'audio.s16',
        'model': model,
        'language': language,
        'prompt': [int(t) for t in prompt],
        'suppress_tokens': sorted({int(t) for t in suppress_tokens}),
        'suppress_blank': True,
        'vad': dict(vad),
        'windows': [
            {
                'offset': float(m['offset']),
                'duration': float(m['duration']),
                'ranges': [[int(a), int(b)] for a, b in r],
            }
            for m, r in zip(meta, ranges, strict=True)
        ],
    }


def pcm_s16(audio: Any) -> Any:
    """The s16 samples of faster-whisper's float audio, which is exactly ``s16 / 32768``.

    Raises ``ValueError`` if a value is not such a sample (the audio did not come from
    ``decode_audio``), rather than writing a lossy copy.
    """
    import numpy as np

    pcm = np.rint(np.asarray(audio, dtype=np.float64) * 32768.0)
    if pcm.size and (pcm.min() < -32768 or pcm.max() > 32767):
        raise ValueError('audio outside the s16 range')
    out = pcm.astype('<i2')
    if not np.array_equal(out.astype(np.float32) / np.float32(32768.0), np.asarray(audio)):
        raise ValueError(
            'audio is not s16 / 32768: not decoded by faster_whisper.audio.decode_audio'
        )
    return out


# ``Segment.seek`` counts these per second (``WhisperModel.frames_per_second`` = 16000 // 160).
FRAMES_PER_SECOND = 100


def tokens_by_window(
    segments: Sequence[tuple[int, Sequence[int]]], meta: Sequence[Mapping[str, Any]]
) -> list[list[int]]:
    """Each window's tokens from the batched pipeline's segments, as ``(seek, tokens)``.

    Without timestamps the pipeline yields exactly one segment per window. A segment names its
    window by ``seek``: ``int(offset * 100)`` of the window in the packed audio (``transcribe.py``
    ``forward``, ``seek=int(chunk_metadata["offset"] * self.model.frames_per_second)``), which
    nothing after the packer touches. The segment's start is not usable for this: with
    ``word_timestamps=True`` it is the first word's time, ``add_word_timestamps`` can move that
    word up to twice the median word duration before the window (it truncates a long first word
    after a pause to ``end - max_duration``) and ``restore_speech_timestamps`` then maps it with
    its chunk's silence, so it lands in the gap before the window's first chunk (A1/fw, ES2004a
    window 1: window at 80.08 s, first word at 79.84 s). A segment whose ``seek`` is not its
    window's offset means the dumped windows are not the ones decoded, and ``ValueError`` says so.
    """
    if len(segments) != len(meta):
        raise ValueError(f'{len(segments)} segments for {len(meta)} windows')
    out = []
    for i, ((seek, tokens), m) in enumerate(zip(segments, meta, strict=True)):
        expected = int(float(m['offset']) * FRAMES_PER_SECOND)
        if int(seek) != expected:
            raise ValueError(f'window {i}: segment has seek {seek}, window {expected}')
        out.append([int(t) for t in tokens])
    return out


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict):
        raise ValueError(f'{path}: not a JSON object')
    return doc


def _write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + '\n')


def merge_timing(out: Path, system: str, rows: Sequence[Mapping[str, Any]]) -> Path:
    """Merge ``rows`` into ``<out>/timing.<system>.json`` by recording; returns the path."""
    path = out / f'timing.{system}.json'
    new = {r['recording_id']: dict(r) for r in rows}
    kept = [f for f in _read(path).get('files', []) if f['recording_id'] not in new]
    files = sorted([*kept, *new.values()], key=lambda f: f['recording_id'])
    _write(path, {'system': system, 'files': files})
    return path


def merge_tokens(out: Path, system: str, tokens: Mapping[str, Sequence[Sequence[int]]]) -> Path:
    """Merge per-window tokens into ``<out>/tokens.<system>.json`` by recording."""
    path = out / f'tokens.{system}.json'
    recordings = dict(_read(path).get('recordings', {}))
    recordings.update({k: [list(w) for w in v] for k, v in tokens.items()})
    _write(path, {'system': system, 'recordings': recordings})
    return path
