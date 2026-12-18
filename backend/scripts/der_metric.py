"""Diarization Error Rate via pyannote.metrics, for the boundary scorers and their tests.

Dev tooling only: ``pyannote.metrics`` is a development dependency and no module under
``backend/app`` imports it (the engine is the only model runtime). The word-level metrics
(WSER, cpWER, islands) stay in ``tests.fixtures.diarization_scoring``.
"""

from __future__ import annotations


def der(
    ref_turns: list[tuple[float, float, str]],
    hyp_turns: list[tuple[float, float, str]],
    collar: float = 0.25,
    skip_overlap: bool = False,
    uri: str = "file",
) -> dict[str, float]:
    """Diarization Error Rate + components via pyannote.metrics.

    ``ref_turns``/``hyp_turns`` are ``(start, end, speaker)`` lists. Reports total DER plus
    missed-detection, false-alarm, and speaker-confusion components.
    """
    from pyannote.core import Annotation
    from pyannote.core import Segment
    from pyannote.metrics.diarization import DiarizationErrorRate

    def _ann(turns: list[tuple[float, float, str]]) -> Annotation:
        ann = Annotation(uri=uri)
        for start, end, spk in turns:
            if end > start:
                ann[Segment(start, end)] = spk
        return ann

    ref, hyp = _ann(ref_turns), _ann(hyp_turns)
    metric = DiarizationErrorRate(collar=collar, skip_overlap=skip_overlap)
    total = float(metric(ref, hyp))
    comp = metric(ref, hyp, detailed=True)
    denom = comp.get("total", 0.0) or 1.0
    return {
        "der": total,
        "missed": comp.get("missed detection", 0.0) / denom,
        "false_alarm": comp.get("false alarm", 0.0) / denom,
        "confusion": comp.get("confusion", 0.0) / denom,
        "ref_speakers": len({t[2] for t in ref_turns}),
        "hyp_speakers": len({t[2] for t in hyp_turns}),
    }
