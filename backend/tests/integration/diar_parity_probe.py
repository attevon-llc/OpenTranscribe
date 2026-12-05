"""Runs INSIDE the worker: diarize clips through ModelManager and print ot-parity-hyp/v1 JSON.

Not a test module (no ``test_`` prefix). ``test_diarization_parity_gate.py`` pipes this file to
``docker exec -i <worker> python3 - id=path ...`` so the engine under test is whatever
``ModelManager.get_diarizer()`` resolves from the worker's own config: the sidecar today, the
engine later, with no URL hard-coded here. Output is one ``HYP=<json>`` line per recording
(library logging shares stdout, so the sentinel prefix is what the host parses).
"""

from __future__ import annotations

import json
import sys

sys.path.insert(0, "/app")

from app.transcription.audio import load_audio
from app.transcription.config import TranscriptionConfig
from app.transcription.model_manager import ModelManager

SAMPLE_RATE = 16000


def main(pairs: list[str]) -> None:
    diarizer = ModelManager.get_instance().get_diarizer(TranscriptionConfig.from_environment())
    engine = type(diarizer).__name__
    for pair in pairs:
        recording_id, _, path = pair.partition("=")
        audio = load_audio(path)
        result, _overlap, _embeddings = diarizer.diarize(audio)
        turns = [
            {"start": float(s), "end": float(e), "speaker": str(spk)}
            for s, e, spk in zip(result.start, result.end, result.speaker, strict=True)
            if float(e) > float(s)
        ]
        doc = {
            "schema": "ot-parity-hyp/v1",
            "recording_id": recording_id,
            "system": "diar-gate",
            "system_meta": {"diarization_provider": engine},
            "audio_sha256": "",
            "duration_s": len(audio) / SAMPLE_RATE,
            "words": [],
            "turns": turns,
        }
        print("HYP=" + json.dumps(doc), flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
