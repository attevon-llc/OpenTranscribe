"""
Shared audio segment utilities for speaker analysis pipelines.

Pure functions — no model or DB dependencies. Used by the voiceprint upgrade's per-file embedding step.
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)


def merge_adjacent_segments(
    segments: list[dict[str, Any]],
    max_gap: float = 0.5,
) -> list[dict[str, Any]]:
    """Merge adjacent/overlapping segments into continuous speaking sections.

    Diarization often splits continuous speech into many short segments at
    sentence or pause boundaries. Merging reconstructs actual speaking turns,
    producing longer audio clips for higher-fidelity analysis.

    Args:
        segments: List of dicts with "start" and "end" float keys.
        max_gap: Maximum gap in seconds between segments to still merge.

    Returns:
        Merged list sorted by start time.
    """
    if len(segments) <= 1:
        return [dict(s) for s in segments]

    sorted_segs = sorted(segments, key=lambda x: x["start"])
    merged = [dict(sorted_segs[0])]

    for seg in sorted_segs[1:]:
        prev = merged[-1]
        if seg["start"] - prev["end"] <= max_gap:
            prev["end"] = max(prev["end"], seg["end"])
        else:
            merged.append(dict(seg))

    return merged


def select_top_segments(
    segments: list[dict[str, Any]],
    min_duration: float = 1.0,
    max_segments: int = 5,
) -> list[dict[str, Any]]:
    """Select the longest segments above a minimum duration threshold.

    Args:
        segments: List of dicts with "start" and "end" keys.
        min_duration: Minimum segment duration in seconds.
        max_segments: Maximum number of segments to return.

    Returns:
        Top segments sorted by duration (longest first).
    """
    sorted_segs = sorted(
        segments,
        key=lambda s: s["end"] - s["start"],
        reverse=True,
    )
    return [s for s in sorted_segs[:max_segments] if s["end"] - s["start"] >= min_duration]


def group_segments_by_speaker(
    segments: list[dict[str, Any]],
    speaker_mapping: dict[str, int],
) -> dict[int, list[dict[str, Any]]]:
    """Group transcript segments by speaker database ID.

    Args:
        segments: List of dicts with "speaker", "start", "end" keys.
        speaker_mapping: Maps speaker label to database speaker ID.

    Returns:
        Dict mapping speaker ID to list of their segments.
    """
    grouped: dict[int, list[dict[str, Any]]] = {}
    for seg in segments:
        label = seg.get("speaker")
        if not label:
            continue
        speaker_id = speaker_mapping.get(label)
        if speaker_id is None:
            continue
        if speaker_id not in grouped:
            grouped[speaker_id] = []
        grouped[speaker_id].append(seg)
    return grouped
