#!/usr/bin/env python3
"""Reference v4 embeddings for the S4 embedding-drift spike.

Embeds each window of a ``spike-embed-drift --mode gen-windows`` list through the **current
sidecar** (``/embed_window``), using the production client unchanged: ``embed_waveform`` from
``app.services.native_embedding_client`` (repeat-fill under 10 s, evenly spaced 10 s tiles above,
mean of the unit tile vectors). No second client is written here.

Run it inside the backend image or venv against a live sidecar (``DIAR_NATIVE_URL``)::

    DIAR_NATIVE_URL=http://localhost:8701 \\
    backend/venv/bin/python tools/engine-spikes/py/embed_reference.py \\
        --windows docs/benchmark-corpus/embed_drift_windows.json \\
        --audio-dir /mnt/nas/datasets/speech --out <out>/S4-reference.json

The output ``{"schema": "ot-embed-vectors/v1", "source": "v4-sidecar", "vectors": {id: [...]}}``
is the ``--reference`` input of ``spike-embed-drift --mode s4``. When ``HF_TOKEN`` is set in the
environment (never read from ``.env``), the revision of the checkpoint the sidecar is built from
is recorded too, for the checkpoint-identity check.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import wave
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[3]
SAMPLE_RATE = 16_000
CHECKPOINT_REPO = 'pyannote/wespeaker-voxceleb-resnet34-LM'


def read_window(path: Path, start_s: float, end_s: float) -> np.ndarray:
    """Return the ``[start_s, end_s)`` slice of a 16 kHz mono PCM16 WAV as float32."""
    with wave.open(str(path), 'rb') as wav:
        if wav.getframerate() != SAMPLE_RATE or wav.getnchannels() != 1 or wav.getsampwidth() != 2:
            raise ValueError(f'{path}: expected 16 kHz mono PCM16')
        wav.setpos(int(start_s * SAMPLE_RATE))
        frames = wav.readframes(int((end_s - start_s) * SAMPLE_RATE))
    return np.frombuffer(frames, dtype='<i2').astype(np.float32) / 32768.0


def checkpoint_revision() -> str | None:
    """Revision of the gated checkpoint, only when an HF token is present in the environment."""
    token = os.environ.get('HF_TOKEN')
    if not token:
        return None
    from huggingface_hub import HfApi

    return HfApi(token=token).model_info(CHECKPOINT_REPO).sha


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--windows', type=Path, required=True)
    parser.add_argument('--audio-dir', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--base-url', default=None, help='sidecar URL (default: DIAR_NATIVE_URL)')
    args = parser.parse_args()

    # The production client lives under backend/, which is not on the path when this runs from the
    # repo root; importing here keeps the path change next to the only use.
    sys.path.insert(0, str(REPO / 'backend'))
    from app.services.native_embedding_client import embed_waveform

    windows = json.loads(args.windows.read_text())['windows']
    vectors: dict[str, list[float]] = {}
    for window in windows:
        samples = read_window(args.audio_dir / window['wav'], window['start_s'], window['end_s'])
        vector = embed_waveform(samples, args.base_url)
        if vector is None:
            print(f'sidecar returned no embedding for {window["id"]}', file=sys.stderr)
            return 1
        vectors[window['id']] = [float(v) for v in vector]

    payload = {
        'schema': 'ot-embed-vectors/v1',
        'source': 'v4-sidecar',
        'checkpoint': {'repo': CHECKPOINT_REPO, 'revision': checkpoint_revision()},
        'vectors': vectors,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload))
    print(f'wrote {len(vectors)} vectors to {args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
