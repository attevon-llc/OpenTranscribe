"""Inputs for the diarization parity gate test: a reference document and rebased thresholds."""

from __future__ import annotations

import copy


def reference_doc(recording_id: str, corpus: str, rttm: str, duration_s: float) -> dict:
    """An ``ot-parity-ref/v1`` for a diarization-only recording.

    ``scored_region`` is the audio length: scoring a clip against a longer reference without
    cropping reports a fake catastrophe (DER about 0.86 for every engine).
    """
    return {
        "schema": "ot-parity-ref/v1",
        "recording_id": recording_id,
        "corpus": corpus,
        "words": [],
        "turns_rttm": rttm,
        "scored_region": [0.0, float(duration_s)],
    }


def rebase_thresholds(thresholds: dict, baseline_path: str) -> dict:
    """Point every diar rule at ``baseline_path`` (the smoke-set baseline, not Tier S)."""
    out = copy.deepcopy(thresholds)
    for rule in out["metrics"].values():
        if rule["family"] == "diar" and "baseline" in rule:
            rule["baseline"] = f"{baseline_path}#{rule['metric']}"
    return out
