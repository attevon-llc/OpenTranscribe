"""The ``v070-native`` producer: the v0.7.0 diar-native sidecar, as a default v0.7.0 install ran it.

Posts the recording through the app's own ``NativeSpeakerDiarizer`` client and stores what the
sidecar returns: exclusive and overlapping turns, the hypothesis, and the centroids (the sidecar
exposes no chunk stages, so ``stages_available`` says ``centroids`` only). Needs a running v0.7.0
sidecar on GPU 1 and its ``/models`` export directory, whose ``*.onnx`` digests identify the
weights; run it in the v0.7.0 backend image. Set ``OT_BANK_CODE_COMMIT`` to the baseline commit.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np

from speaker_bank import audio
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.keys import key_document, make_policy, model_ref
from speaker_bank.producers import outputs
from speaker_bank.producers.base import Product
from speaker_bank.producers.community1 import REPOSITORY, provenance
from speaker_bank.producers.v070_pyannote import speaker_product
from speaker_bank.store import sha256_file

_TOOL = 'speaker_bank.v070_native/1'
MODELS_ENV = 'OT_BANK_NATIVE_MODELS_DIR'


class V070NativeProducer:
    """Produces chunk and speaker output with the v0.7.0 native diarizer sidecar."""

    name = 'v070-native'
    kinds: tuple[str, ...] = ('chunk', 'speaker')
    extras: dict[str, tuple[str, ...]] = {
        'chunk': ('rttm', 'full.rttm', 'hyp.json'),
        'speaker': (),
    }

    def __init__(self, base_url: str | None = None, models_dir: Path | None = None) -> None:
        """Create the producer from a base URL and the sidecar model export directory."""
        self.base_url = base_url
        env = os.environ.get(MODELS_ENV)
        self.models_dir = models_dir or (Path(env) if env else None)

    def _weights(self) -> dict[str, str]:
        if self.models_dir is None or not self.models_dir.is_dir():
            raise BankError(f'name the sidecar model export directory with ${MODELS_ENV}')
        files = sorted(self.models_dir.rglob('*.onnx'))
        if not files:
            raise BankError(f'no *.onnx files under {self.models_dir}')
        return {p.relative_to(self.models_dir).as_posix(): sha256_file(p) for p in files}

    def key_document(self, kind: str) -> dict[str, Any]:
        """Return the key document that identifies the output of ``kind``."""
        model = model_ref('diar-native-community-1', REPOSITORY, 'sidecar-export', self._weights())
        identity = {
            'producer': self.name,
            'kind': kind,
            'embedding_model': model,
            'segmentation': {'kind': 'model', **model},
            'policy': make_policy(
                'chunk' if kind == 'chunk' else 'speaker_system',
                normalisation='none' if kind == 'chunk' else 'l2',
                math='n/a',
                execution='sidecar',
                step_s=1.0 if kind == 'chunk' else None,
            ),
        }
        stages = ['centroids'] if kind == 'chunk' else ['vectors']
        return key_document(
            identity, stages_available=stages, provenance=provenance(_TOOL, gpu='sidecar')
        )

    def produce(
        self, recording: Recording, labels: list[dict[str, Any]], kinds: list[str]
    ) -> dict[str, Product]:
        """Diarize one recording with the native sidecar and return the requested kinds."""
        from app.services.transcription.config import TranscriptionConfig
        from app.transcription import diarizer_native

        samples = audio.read_wav(recording.audio_path)
        client = diarizer_native.NativeSpeakerDiarizer(
            TranscriptionConfig(), base_url=self.base_url
        )
        client.load_model()
        out, wav = client._post_own_copy(samples, diarizer_native._diarize_budget_s(samples), False)
        Path(wav).unlink()
        excl = [
            (float(s['start']), float(s['end']), str(s['speaker']))
            for s in out.get('exclusive_segments', [])
        ]
        full = [
            (float(s['start']), float(s['end']), str(s['speaker'])) for s in out.get('segments', [])
        ]
        centroids = np.asarray(
            out.get('centroids') or np.zeros((0, 256)), dtype=np.float32
        ).reshape(-1, 256)
        present = sorted({spk for _, _, spk in excl})
        # The sidecar names centroid ``i`` ``SPEAKER_{i:02d}`` (``NativeSpeakerDiarizer._native_embeddings``).
        speakers = [f'SPEAKER_{i:02d}' for i in range(centroids.shape[0])]
        rows = [
            {'row': i, 'sys_speaker': s, 'participant_id': None, 'ref_speaker': None}
            for i, s in enumerate(speakers)
        ]
        files = {
            'rttm': outputs.rttm_text(recording.recording_id, excl),
            'full.rttm': outputs.rttm_text(recording.recording_id, full),
            'hyp.json': outputs.hyp_document(recording, self.name, excl, {'engine': 'diar-native', 'num_speakers': out.get('num_speakers', len(present))}),
        }  # fmt: skip # hand-aligned literal layout
        products: dict[str, Product] = {}
        if 'chunk' in kinds:
            products['chunk'] = Product({'centroids': centroids}, rows, files)
        if 'speaker' in kinds:
            products['speaker'] = speaker_product(speakers, centroids, excl, labels)
        return products
