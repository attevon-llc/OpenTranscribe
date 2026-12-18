"""The ``v070-pyannote`` producer: the app's own in-process diarizer, as v0.7.0 ran it.

Runs ``app.transcription.diarizer.SpeakerDiarizer`` (the PyAnnote fork, community-1) with a
pipeline hook that captures the binarised segmentations and the chunk embeddings, then stores
turns (exclusive and overlapping), the hypothesis, the centroids and every chunk stage. Run it
**in the v0.7.0 backend image** (Python 3.13, the fork, torch) from baseline commit a213e319d:
that is the environment that shipped, and it stays reproducible after the Python path is deleted
from the tree. Set ``OT_BANK_CODE_COMMIT`` to that commit (the image has no git).
"""

from __future__ import annotations

from typing import Any

import numpy as np

from speaker_bank import audio
from speaker_bank.catalog import Recording
from speaker_bank.keys import key_document, make_policy
from speaker_bank.producers import outputs
from speaker_bank.producers.base import Product
from speaker_bank.producers.community1 import (
    embedding_model,
    provenance,
    segmentation_model,
    snapshot_dir,
)
from speaker_bank.producers.mapping import map_speakers
from speaker_bank.producers.pyannote_stages import clustering_stages

_TOOL = 'speaker_bank.v070_pyannote/1'
CHUNK_STAGES = (
    'segmentation_u8', 'embeddings', 'chunk_start_s', 'train_chunk_idx', 'train_speaker_idx',
    'ahc_clusters', 'plda_features', 'plda_phi', 'vbx_gamma', 'vbx_pi', 'hard_clusters', 'centroids',
)  # fmt: skip # hand-wrapped call kept readable


def unit_rows(centroids: np.ndarray) -> np.ndarray:
    """L2-normalise rows; zero rows stay zero (the app drops them)."""
    norms = np.linalg.norm(centroids, axis=1, keepdims=True)
    return np.where(norms > 1e-8, centroids / np.where(norms > 1e-8, norms, 1.0), 0.0).astype(
        np.float32
    )


class V070PyannoteProducer:
    """Produces chunk and speaker output with the v0.7.0 pyannote diarizer."""

    name = 'v070-pyannote'
    kinds: tuple[str, ...] = ('chunk', 'speaker')
    extras: dict[str, tuple[str, ...]] = {
        'chunk': ('rttm', 'full.rttm', 'hyp.json'),
        'speaker': (),
    }

    def __init__(self, device: str = 'cuda') -> None:
        """Create the producer for a torch device; the diarizer loads lazily."""
        self.device = device
        self._diarizer: Any = None

    def key_document(self, kind: str) -> dict[str, Any]:
        """Return the key document that identifies the output of ``kind``."""
        snap = snapshot_dir()
        policy = 'chunk' if kind == 'chunk' else 'speaker_system'
        identity = {
            'producer': self.name,
            'kind': kind,
            'embedding_model': embedding_model(snap),
            'segmentation': segmentation_model(snap),
            'policy': make_policy(
                policy,
                normalisation='none' if kind == 'chunk' else 'l2',
                math='fp32',
                execution=self.device,
                step_s=1.0 if kind == 'chunk' else None,
            ),
        }
        stages = list(CHUNK_STAGES) if kind == 'chunk' else ['vectors']
        return key_document(identity, stages_available=stages, provenance=provenance(_TOOL))

    def _load(self) -> Any:
        if self._diarizer is None:
            from app.services.transcription.config import TranscriptionConfig
            from app.transcription.diarizer import SpeakerDiarizer

            # The dataclass defaults are the app's (speakers 1..20); from_environment() reads the DB.
            config = TranscriptionConfig(diarization_device=self.device)
            diarizer = SpeakerDiarizer(config)
            diarizer.load_model()
            self._diarizer = diarizer
        return self._diarizer

    def _run(self, samples: np.ndarray) -> tuple[Any, Any, dict[str, Any]]:
        import torch

        diarizer = self._load()
        captured: dict[str, Any] = {}

        def hook(step_name: str, step_artefact: Any = None, **_: Any) -> None:
            if step_name in ('binarization', 'embeddings') and step_artefact is not None:
                captured[step_name] = step_artefact

        waveform = torch.from_numpy(samples).unsqueeze(0)
        raw = diarizer._run_pipeline_with_oom_retry(
            {'waveform': waveform, 'sample_rate': audio.SAMPLE_RATE}, hook=hook
        )
        return diarizer, raw, captured

    @staticmethod
    def _turns(annotation: Any) -> list[outputs.Turn]:
        return [
            (float(s.start), float(s.end), str(spk))
            for s, _, spk in annotation.itertracks(yield_label=True)
        ]

    def produce(
        self, recording: Recording, labels: list[dict[str, Any]], kinds: list[str]
    ) -> dict[str, Product]:
        """Diarize one recording with pyannote and return the requested kinds."""
        samples = audio.read_wav(recording.audio_path)
        diarizer, raw, captured = self._run(samples)
        exclusive = diarizer._extract_diarization(raw, prefer_exclusive=True)
        full = diarizer._extract_diarization(raw, prefer_exclusive=False)
        excl_turns, full_turns = self._turns(exclusive), self._turns(full)
        centroids = np.asarray(
            getattr(raw, 'speaker_embeddings', np.zeros((0, 256))), dtype=np.float32
        )
        speakers = list(exclusive.labels())[: centroids.shape[0]]
        binarized, embeddings = captured['binarization'], np.asarray(captured['embeddings'])
        window = binarized.sliding_window
        stages = clustering_stages(diarizer._pipeline.clustering, embeddings, binarized)
        chunk_rows = [
            {'row': i, 'sys_speaker': spk, 'participant_id': None, 'ref_speaker': None}
            for i, spk in enumerate(speakers)
        ]
        files = {
            'rttm': outputs.rttm_text(recording.recording_id, excl_turns),
            'full.rttm': outputs.rttm_text(recording.recording_id, full_turns),
            'hyp.json': outputs.hyp_document(recording, self.name, excl_turns, {'engine': 'pyannote-fork', 'num_speakers': len(speakers)}),
        }  # fmt: skip # hand-aligned literal layout
        products: dict[str, Product] = {}
        if 'chunk' in kinds:
            tensors = {
                'segmentation_u8': np.asarray(binarized.data > 0.5, dtype=np.uint8),
                'embeddings': embeddings.astype(np.float32),
                'chunk_start_s': window.start
                + window.step * np.arange(embeddings.shape[0], dtype=np.float64),
                'centroids': centroids,
                **stages,
            }
            products['chunk'] = Product(tensors, chunk_rows, files)
        if 'speaker' in kinds:
            products['speaker'] = speaker_product(speakers, centroids, excl_turns, labels)
        return products


def speaker_product(
    speakers: list[str],
    centroids: np.ndarray,
    turns: list[outputs.Turn],
    labels: list[dict[str, Any]],
) -> Product:
    """One unit vector per system speaker, with the reference participant it overlaps most."""
    mapping = map_speakers(turns, labels)
    vectors = unit_rows(centroids)
    keep = [i for i, spk in enumerate(speakers) if np.linalg.norm(vectors[i]) > 0]
    rows: list[dict[str, Any]] = []
    for new, i in enumerate(keep):
        info = mapping.get(speakers[i], {})
        rows.append(
            {
                'row': new,
                'sys_speaker': speakers[i],
                'participant_id': info.get('participant_id'),
                'ref_speaker': info.get('ref_speaker'),
                'speech_s': info.get('speech_s'),
                'map_overlap_s': info.get('overlap_s'),
                'map_purity': info.get('purity'),
                'flags': [],
            }
        )
    return Product({'vectors': vectors[keep]}, rows)
