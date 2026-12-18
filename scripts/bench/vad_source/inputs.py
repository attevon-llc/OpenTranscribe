"""What the region study reads: bank tensors (verified first), reference labels and words, dumps.

Every bank file read is verified against the committed manifest before the first read
(``speaker_bank.consume`` and ``store.verify``); nothing is computed and nothing is written back.
A recording the key set does not have is reported by the bank layer, never recomputed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parity.normalize import tokenize
from parity.region import crop_tokens, effective_region
from parity.schema import load_reference
from speaker_bank import catalog, consume, store
from speaker_bank.errors import BankError

from vad_source import activity
from vad_source.metrics import Interval

WINDOWS_FILE = 'windows.json'
PCM_FILE = 'audio.s16'


@dataclass(slots=True)
class RecordingInput:
    """One recording: the stored activity, the reference speech and the Silero dump to compare."""

    dataset: str
    recording_id: str
    audio_sha256: str
    n_samples: int
    activity: activity.Activity
    region: Interval
    turns: list[Interval]
    word_intervals: list[Interval]
    word_midpoints: list[float]
    template: dict[str, Any]
    dump_dir: Path


def _label_turns(layout: store.Layout, dataset: str, recording_id: str) -> list[Interval]:
    path = layout.labels(dataset, recording_id)
    rows = (json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line)
    return [(float(r['start_s']), float(r['end_s'])) for r in rows]


def _verify(
    layout: store.Layout, key_id: str, recordings: list[tuple[str, str]], manifest: Path, keys: Path
) -> None:
    consume.verify_read_set(layout, manifest, keys, key_id, recordings)
    prefixes = tuple(f'labels/{d}/{r}.labels.jsonl' for d, r in recordings)
    problems = store.verify(layout, manifest, keys, prefixes=prefixes)
    if problems:
        raise BankError('reference labels differ from the manifest: ' + '; '.join(problems))


def load(
    *,
    set_name: str,
    key_id: str,
    layout: store.Layout,
    refs: Path,
    silero_windows: Path,
    manifest: Path = store.DEFAULT_MANIFEST,
    keys: Path = store.DEFAULT_KEYS,
) -> list[RecordingInput]:
    """The recordings of ``set_name`` that ``key_id`` holds, verified and read."""
    chosen = catalog.resolve_set(set_name, catalog.load_sets(), catalog.load_catalog())
    held = {r for _, r in consume.recordings_of(layout, key_id, {c.recording_id for c in chosen})}
    pairs = [(c.dataset, c.recording_id) for c in chosen if c.recording_id in held]
    _verify(layout, key_id, pairs, manifest, keys)
    out = []
    for dataset, recording_id in pairs:
        path = layout.recording_file(key_id, dataset, recording_id, 'safetensors')
        tensors, meta = store.read_tensors(path)
        dump_dir = silero_windows / recording_id
        template = json.loads((dump_dir / WINDOWS_FILE).read_text(encoding='utf-8'))
        if template['audio_sha256'] != meta['recording_sha256']:
            raise BankError(f'{recording_id}: the dump and the bank hold different audio')
        n_samples = int(template['samples'])
        ref = load_reference(refs / dataset / f'{recording_id}.json')
        region = effective_region(ref.scored_region, n_samples / activity.SR)
        tokens = crop_tokens(tokenize((w.w, w.start, w.end, w.speaker) for w in ref.words), region)
        words = [(t.start, t.end) for t in tokens if t.start is not None and t.end is not None]
        out.append(
            RecordingInput(
                dataset=dataset,
                recording_id=recording_id,
                audio_sha256=meta['recording_sha256'],
                n_samples=n_samples,
                activity=activity.aggregate(tensors['segmentation_u8'], tensors['chunk_start_s']),
                region=region,
                turns=_label_turns(layout, dataset, recording_id),
                word_intervals=words,
                word_midpoints=[(a + b) / 2.0 for a, b in words],
                template=template,
                dump_dir=dump_dir,
            )
        )
    return out
