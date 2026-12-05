#!/usr/bin/env python3
"""Writes the golden waveform JSON the Rust `waveform_matches_python` test compares against.

The oracle is the v0.7.0 generator, `WaveformGenerator.generate_from_16khz_wav`, run on the
committed fixtures in backend/tests/fixtures/media. Run from the repository root with the backend
venv, then commit the output:

    PYTHONPATH=backend backend/venv/bin/python \
        engine/crates/ot-engine-audio/tests/golden/make_waveform_golden.py

Only the oracle's own output is written; nothing here re-implements it.
"""

import json
from pathlib import Path

from app.tasks.transcription.waveform_generator import WaveformGenerator

ROOT = Path(__file__).resolve().parents[5]
FIXTURES = ROOT / "backend/tests/fixtures/media"
OUT = Path(__file__).resolve().parent

for name in ("sample_short", "fox_speech"):
    # The constructor only checks that ffmpeg exists; this path never calls it.
    generator = WaveformGenerator.__new__(WaveformGenerator)
    generator.audio_stream_index = None
    result = generator.generate_from_16khz_wav(str(FIXTURES / f"{name}.wav"))
    (OUT / f"{name}.waveform.json").write_text(json.dumps(result, indent=1) + "\n")
    print(name, {k: (v["samples"], round(v["duration"], 4)) for k, v in result.items()})
