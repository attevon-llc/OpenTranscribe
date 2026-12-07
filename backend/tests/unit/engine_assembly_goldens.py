"""The assembly goldens as the engine's wire messages and as the dicts the save path stores.

The goldens (``fixtures/engine_assembly``) hold what the Python finalize stage returned. The
engine's ``ASSIGNED`` assembly is held to them in Rust; the backend tests here send them through
the wire mapping.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.engine_client._gen import engine_pb2 as pb

GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "engine_assembly"
#: The stage of the goldens with boundary smoothing on: the transcript as it is saved.
STAGE = "finalized_on"


def case_names() -> list[str]:
    """Every golden case."""
    return sorted(p.name.removesuffix(".out.json") for p in GOLDENS.glob("*.out.json"))


def golden_stage(case: str) -> list[dict[str, Any]]:
    """The segments of one case after the Python finalize stage."""
    stages: dict[str, list[dict[str, Any]]] = json.loads(
        (GOLDENS / f"{case}.out.json").read_text()
    )["stages"]
    return stages[STAGE]


def assigned_wire(segments: list[dict[str, Any]], result: pb.JobResult) -> None:
    """Add ``segments`` to ``result.assigned_segments`` as the engine would send them."""
    for seg in segments:
        wire = result.assigned_segments.add(
            text=seg["text"], start_s=seg["start"], end_s=seg["end"], speaker=seg["speaker"]
        )
        for word, start, end, probability, speaker, _margin in seg["words"]:
            wire.words.add(
                word=word,
                start_s=start,
                end_s=end,
                probability=0.0 if probability is None else probability,
                speaker=speaker,
            )


def saved_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The segment dicts the save path reads, without the engine-only overlap margin."""
    return [
        {
            "text": seg["text"],
            "start": seg["start"],
            "end": seg["end"],
            "speaker": seg["speaker"],
            "words": [
                {
                    "word": word,
                    "start": start,
                    "end": end,
                    "probability": 0.0 if probability is None else probability,
                    "speaker": speaker,
                }
                for word, start, end, probability, speaker, _margin in seg["words"]
            ],
        }
        for seg in segments
    ]
