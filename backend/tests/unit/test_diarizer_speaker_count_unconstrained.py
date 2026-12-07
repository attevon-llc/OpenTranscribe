"""The in-process pyannote diarizer never constrains the speaker count.

Diarization finds however many speakers the audio holds (embeddings plus a similarity
threshold). The pipeline is called with no ``num_speakers`` / ``min_speakers`` /
``max_speakers`` argument, and a result with more speakers than the old default cap of 20
comes through whole. The pipeline here is a fake: no GPU, no model download.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from app.transcription.config import TranscriptionConfig
from app.transcription.diarizer import SpeakerDiarizer

SPEAKERS = 25  # more than the retired default ceiling of 20


class _Track:
    def __init__(self, start: float, end: float) -> None:
        self.start, self.end = start, end


class _Annotation:
    def __init__(self, speakers: int) -> None:
        self._speakers = speakers

    def itertracks(self, yield_label: bool = True):
        return iter(
            [(_Track(float(i), i + 0.9), None, f"SPEAKER_{i:02d}") for i in range(self._speakers)]
        )

    def labels(self):
        return [f"SPEAKER_{i:02d}" for i in range(self._speakers)]


class _FakePipeline:
    segmentation_batch_size = 16

    def __init__(self, speakers: int) -> None:
        self._speakers = speakers
        self.calls: list[dict] = []

    def __call__(self, audio_input, **kwargs):
        self.calls.append(kwargs)
        annotation = _Annotation(self._speakers)
        return SimpleNamespace(
            speaker_diarization=annotation, exclusive_speaker_diarization=annotation
        )


def _diarizer(pipeline: _FakePipeline) -> SpeakerDiarizer:
    config = TranscriptionConfig(
        device="cpu",
        diarization_device="cpu",
        enable_overlap_detection=False,
        enable_native_embeddings=False,
    )
    diarizer = SpeakerDiarizer(config)
    diarizer._pipeline = pipeline
    return diarizer


def test_the_pipeline_is_called_with_no_speaker_count_argument():
    pipeline = _FakePipeline(speakers=2)

    _diarizer(pipeline).diarize(np.zeros(16000, dtype=np.float32))

    assert len(pipeline.calls) == 1
    assert not {"num_speakers", "min_speakers", "max_speakers"} & set(pipeline.calls[0])


def test_more_speakers_than_the_old_default_ceiling_all_come_back():
    pipeline = _FakePipeline(speakers=SPEAKERS)

    diarize_df, _overlap, _embeddings = _diarizer(pipeline).diarize(
        np.zeros(16000, dtype=np.float32)
    )

    assert len(set(diarize_df.speaker)) == SPEAKERS
