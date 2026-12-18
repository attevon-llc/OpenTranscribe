"""The ``reference`` producer: vectors cut from the reference turns themselves.

``turn``: one vector per reference turn whose clean (non-overlapped) speech is at least
``min_turn_s``, embedded under the window rule and pooled (mean of unit window vectors). Exact
labels, so cross-file clustering can be scored against participants. ``speaker``: one vector per
(recording, participant), pooled from that recording's stored turn vectors weighted by clean
speech seconds; it needs no model call, and the turn vectors stay re-poolable later.

The embedder is the WeSpeaker ResNet34-LM of the community-1 snapshot, the weights v0.7.0 ran
(the diar-native sidecar serves the same weights as ONNX, cosine 0.9999997 apart).
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from parity.schema import BANK_LABELS_SCHEMA

from speaker_bank import audio, windows
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.exporter import load_vectors
from speaker_bank.keys import (
    POLICIES,
    POLICY_VERSION,
    key_document,
    make_policy,
    reference_segmentation,
)
from speaker_bank.producers.base import Product
from speaker_bank.producers.community1 import embedding_model, provenance, snapshot_dir
from speaker_bank.store import Layout

_BATCH = 16
_DIM = 256
_TOOL = 'speaker_bank.reference/1'


class ReferenceProducer:
    """Produces embeddings from the reference labels with the reference embedder."""

    name = 'reference'
    kinds: tuple[str, ...] = ('turn', 'speaker')
    extras: dict[str, tuple[str, ...]] = {'turn': (), 'speaker': ()}

    def __init__(self, layout: Layout, device: str = 'cpu') -> None:
        """Create the producer for a bank layout and torch device."""
        self.layout = layout
        self.device = device
        self._snapshot: Path | None = None
        self._embedder: Any = None

    def _snap(self) -> Path:
        if self._snapshot is None:
            self._snapshot = snapshot_dir()
        return self._snapshot

    def key_document(self, kind: str) -> dict[str, Any]:
        """Return the key document that identifies the output of ``kind``."""
        policy_name = 'turn' if kind == 'turn' else 'speaker_reference'
        identity = {
            'producer': self.name,
            'kind': kind,
            'embedding_model': embedding_model(self._snap()),
            'segmentation': reference_segmentation(BANK_LABELS_SCHEMA),
            'policy': make_policy(
                policy_name,
                normalisation='l2',
                math='fp32',
                execution=self.device,
            ),
        }
        stages = ['vectors', 'window_count', 'quality'] if kind == 'turn' else ['vectors']
        return dict(key_document(identity, stages_available=stages, provenance=provenance(_TOOL)))

    def _embed(self, windows_in: list[np.ndarray]) -> np.ndarray:
        """Raw (unnormalised) embeddings of 10 s windows, batched."""
        import torch

        if self._embedder is None:
            from pyannote.audio import Pipeline

            pipeline = Pipeline.from_pretrained(str(self._snap()))
            if pipeline is None:
                raise BankError('the community-1 snapshot did not load')
            self._embedder = pipeline.to(torch.device(self.device))._embedding
        out = []
        for i in range(0, len(windows_in), _BATCH):
            batch = torch.from_numpy(np.stack(windows_in[i : i + _BATCH])).unsqueeze(1)
            with torch.inference_mode():
                emb = self._embedder(batch)
            out.append(emb.detach().cpu().numpy() if hasattr(emb, 'detach') else np.asarray(emb))
        return np.concatenate(out).astype(np.float32)

    def _turn_product(self, recording: Recording, labels: list[dict[str, Any]]) -> Product:
        min_turn = POLICIES[POLICY_VERSION]['turn']['min_turn_s']
        samples = audio.read_wav(recording.audio_path)
        eligible = []
        for row in labels:
            spans = row['clean_spans']
            clean_s = round(sum(b - a for a, b in spans), 3)
            if clean_s >= min_turn:
                eligible.append((row, spans, clean_s))
        span_windows: list[list[np.ndarray]] = []
        for _, spans, _ in eligible:
            clip = np.concatenate(
                [samples[int(a * audio.SAMPLE_RATE) : int(b * audio.SAMPLE_RATE)] for a, b in spans]
            )
            span_windows.append(windows.fit_to_window(clip))
        flat = [w for ws in span_windows for w in ws]
        raw = self._embed(flat) if flat else np.zeros((0, _DIM), np.float32)
        vectors: list[np.ndarray] = []
        counts: list[int] = []
        quality: list[float] = []
        rows: list[dict[str, Any]] = []
        cursor = 0
        for (row, _, clean_s), ws in zip(eligible, span_windows, strict=True):
            pooled = windows.pool_unit(raw[cursor : cursor + len(ws)])
            cursor += len(ws)
            if pooled is None:
                continue
            vec, q = pooled
            rows.append(
                {
                    'row': len(vectors),
                    'turn_id': row['turn_id'],
                    'start_s': row['start_s'],
                    'end_s': row['end_s'],
                    'speech_s': clean_s,
                    'ref_speaker': row['ref_speaker'],
                    'participant_id': row['participant_id'],
                    'sys_speaker': None,
                    'flags': ['overlap_trimmed'] if row['overlap_s'] > 0 else [],
                }
            )
            vectors.append(vec)
            counts.append(len(ws))
            quality.append(q)
        tensors = {
            'vectors': np.stack(vectors) if vectors else np.zeros((0, _DIM), np.float32),
            'window_count': np.asarray(counts, dtype=np.uint16),
            'quality': np.asarray(quality, dtype=np.float32),
        }
        return Product(tensors, rows)

    def _stored_turns(
        self, recording: Recording
    ) -> tuple[dict[str, np.ndarray], list[dict[str, Any]]]:
        turn_key = self.key_document('turn')['key_id']
        path = self.layout.recording_file(
            turn_key, recording.dataset, recording.recording_id, 'safetensors'
        )
        if not path.is_file():
            raise BankError(
                f'{recording.key}: the turn vectors must exist before the speaker vectors'
            )
        tensors, _, rows = load_vectors(self.layout, turn_key, recording)
        return tensors, rows

    @staticmethod
    def _speaker_product(
        tensors: dict[str, np.ndarray],
        turn_rows: list[dict[str, Any]],
        labels: list[dict[str, Any]],
    ) -> Product:
        groups: dict[str, list[int]] = defaultdict(list)
        for row in turn_rows:
            groups[row['participant_id']].append(row['row'])
        ref_speaker = {r['participant_id']: r['ref_speaker'] for r in labels}
        vectors: list[np.ndarray] = []
        rows: list[dict[str, Any]] = []
        for participant_id in sorted(groups):
            idx = groups[participant_id]
            weights = np.asarray([turn_rows[i]['speech_s'] for i in idx], dtype=np.float64)
            mean = (tensors['vectors'][idx].astype(np.float64) * weights[:, None]).sum(axis=0)
            length = float(np.linalg.norm(mean))
            if length <= 0:
                continue
            rows.append(
                {
                    'row': len(vectors),
                    'turn_id': None,
                    'start_s': min(turn_rows[i]['start_s'] for i in idx),
                    'end_s': max(turn_rows[i]['end_s'] for i in idx),
                    'speech_s': round(float(weights.sum()), 3),
                    'ref_speaker': ref_speaker[participant_id],
                    'participant_id': participant_id,
                    'sys_speaker': None,
                    'flags': [],
                }
            )
            vectors.append((mean / length).astype(np.float32))
        return Product(
            {'vectors': np.stack(vectors) if vectors else np.zeros((0, _DIM), np.float32)}, rows
        )

    def produce(
        self, recording: Recording, labels: list[dict[str, Any]], kinds: list[str]
    ) -> dict[str, Product]:
        """Produce the requested kinds for one recording from its stored labels."""
        out: dict[str, Product] = {}
        if 'turn' in kinds:
            out['turn'] = self._turn_product(recording, labels)
        if 'speaker' in kinds:
            if 'turn' in out:
                tensors, turn_rows = out['turn'].tensors, out['turn'].rows
            else:
                tensors, turn_rows = self._stored_turns(recording)
            out['speaker'] = self._speaker_product(tensors, turn_rows, labels)
        return out
