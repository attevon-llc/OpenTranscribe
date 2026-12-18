"""Replay a frozen raw inference (``*.rawinfer.json``) into speaker-assigned segments.

The boundary harnesses (``benchmark_boundary.py`` and the GPU-free regression test) judge
boundary smoothing on frozen recognition and diarization output. The engine assembles a live
job's transcript itself; this is the Python oracle of that assembly, the same functions that
wrote the goldens the engine is held to (``scripts/engine/fixtures/gen_assembly_goldens.py``):
sentence splitting, dedup and overlap clamping, then the vectorised speaker assignment. Boundary
smoothing, resegmentation and merging are left to the caller, which compares them off and on.
"""

from __future__ import annotations

from typing import Any

import numpy as np


def replay_assigned(frozen: dict[str, Any]) -> list[dict[str, Any]]:
    """The assigned segments of a frozen raw inference, before boundary smoothing.

    Args:
        frozen: A ``*.rawinfer.json`` payload (``raw_segments``, ``diarize_records`` and the
            ``config_snapshot`` the job ran with).

    Returns:
        Segments with a speaker on every segment and word.
    """
    from app.services.diarization.diarize_result import DiarizeResult
    from app.services.diarization.segment_dedup import clean_segments
    from app.services.diarization.speaker_assigner import assign_speakers

    segments = clean_segments(frozen["raw_segments"])
    records = frozen["diarize_records"]
    frame = DiarizeResult(
        start=np.array([r["start"] for r in records]),
        end=np.array([r["end"] for r in records]),
        speaker=np.array([r["speaker"] for r in records]),
    )
    assigned: list[dict[str, Any]] = assign_speakers(frame, {"segments": segments})["segments"]
    return assigned
