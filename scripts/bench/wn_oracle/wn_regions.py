"""``ot-speech-regions/v1``: speech chunks handed to the faster-whisper oracle instead of its VAD.

``BatchedInferencePipeline.transcribe`` has two ways to skip Silero, and they are not the same
decode. ``clip_timestamps`` (``transcribe.py``, the ``else`` branch after ``if not
clip_timestamps``) turns each clip into ONE window: no ``collect_chunks`` packing to 30 s, no
``restore_speech_timestamps``, and a clip over 30 s is cut to its first 30 s. The pipeline's own
path packs the VAD's chunks into windows of several speech ranges. To decode the same windows
``ot-whisper-bench`` reads from ``windows.json``, the oracle keeps that path and replaces only the
function that returns the chunks: ``replaces_vad`` swaps ``faster_whisper.transcribe.
get_speech_timestamps`` for the duration of one ``transcribe`` call.

Document::

    {"schema": "ot-speech-regions/v1", "arm": "A1/fw", "vad": {...},
     "recordings": {"<id>": {"audio_sha256": "...", "samples": 16789675,
                             "chunks": [{"start": 0, "end": 160000}, ...]}}}

``start`` and ``end`` are sample indices of the 16 kHz audio ``decode_audio`` returns, ascending,
disjoint, each at most 30 s. Standard library only (faster-whisper is imported on use).
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from unittest import mock

SCHEMA = 'ot-speech-regions/v1'
SAMPLE_RATE = 16000
MAX_CHUNK_SAMPLES = 30 * SAMPLE_RATE


def load(path: Path) -> dict[str, Any]:
    """The document at ``path``, validated: schema, ordering, bounds and the 30 s limit."""
    doc = json.loads(path.read_text(encoding='utf-8'))
    if doc.get('schema') != SCHEMA:
        raise ValueError(f'{path}: schema {doc.get("schema")!r}, expected {SCHEMA!r}')
    for recording, entry in doc['recordings'].items():
        _check(recording, entry['chunks'], int(entry['samples']))
    return cast(dict[str, Any], doc)


def _check(recording: str, chunks: list[dict[str, int]], samples: int) -> None:
    previous = 0
    for i, chunk in enumerate(chunks):
        start, end = int(chunk['start']), int(chunk['end'])
        if not previous <= start < end <= samples:
            raise ValueError(f'{recording}: chunk {i} [{start}, {end}) is out of order or bounds')
        if end - start > MAX_CHUNK_SAMPLES:
            raise ValueError(f'{recording}: chunk {i} is longer than 30 s')
        previous = end


def chunks_of(doc: dict[str, Any], recording: str) -> dict[str, Any]:
    """The entry of ``recording``; a recording the document lacks is an error, never Silero."""
    try:
        entry: dict[str, Any] = doc['recordings'][recording]
    except KeyError as exc:
        raise SystemExit(f'no speech regions for recording {recording!r}') from exc
    return entry


@contextmanager
def replaces_vad(entry: dict[str, Any]) -> Iterator[None]:
    """Within the block, faster-whisper's VAD stage returns ``entry['chunks']``.

    The replacement refuses audio of another length than the one the regions were made for.
    """
    transcribe = importlib.import_module('faster_whisper.transcribe')

    expected = int(entry['samples'])
    chunks = [{'start': int(c['start']), 'end': int(c['end'])} for c in entry['chunks']]

    def regions(audio: Any, *_args: object, **_kwargs: object) -> list[dict[str, int]]:
        if len(audio) != expected:
            raise ValueError(f'regions are for {expected} samples, the audio has {len(audio)}')
        return [dict(c) for c in chunks]

    with mock.patch.object(transcribe, 'get_speech_timestamps', regions):
        yield
