"""The engine's gender window policy equals the Python task's, on fixed inputs.

``engine/crates/ot-engine-diar/tests/fixtures/gender_policy.json`` holds speaker spans, scripted
model answers and the verdict the Python path reaches for them. The Rust test
``tests/gender_policy.rs`` replays the same file against ``ot-engine-diar``'s policy, so the two
implementations are pinned to one oracle until the Python path is deleted. Regenerate the
fixture's ``expected`` blocks only by running this module's ``python_verdict`` over its cases.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import numpy as np
import pytest

from app.services import audio_segment_utils
from app.tasks import speaker_attribute_inference as inference
from app.tasks import speaker_attribute_task as task

if TYPE_CHECKING:
    from app.models.speaker import Speaker
    from app.services.speaker_attribute_service import SpeakerAttributeService

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "engine"
    / "crates"
    / "ot-engine-diar"
    / "tests"
    / "fixtures"
    / "gender_policy.json"
)
SAMPLE_RATE = 16000
SPEAKER_ID = 1


class _ScriptedService:
    """The service's ``_run_inference`` over scripted softmax outputs, argmax as in Python."""

    def __init__(self, probs: list[list[float]]) -> None:
        self._probs = list(probs)

    def _run_inference(self, audio_np: np.ndarray) -> tuple[str, float]:
        pair = np.asarray(self._probs.pop(0), dtype=np.float32)
        predicted = int(np.argmax(pair))
        return ("female", "male")[predicted], float(pair[predicted])


def python_windows(case: dict[str, Any]) -> list[tuple[float, float]]:
    """The windows the Python task fetches for one speaker's spans."""
    segs = [{"start": s, "end": e} for s, e in case["spans"]]
    merged = audio_segment_utils.merge_adjacent_segments(segs)
    selected = audio_segment_utils.select_top_segments(
        merged, min_duration=task.SPEAKER_SHORT_SEGMENT_MIN_DURATION, max_segments=5
    )
    return [
        (w["start"], w["end"])
        for w in (
            audio_segment_utils.center_window(seg, case["max_clip_seconds"]) for seg in selected
        )
    ]


def python_verdict(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any] | None:
    """The speaker's stored verdict, through the real fetch loop and the real vote."""

    def fetch(_source: str, start: float, duration: float, **_kw: Any) -> np.ndarray:
        return np.zeros(round(duration * SAMPLE_RATE), dtype=np.float32)

    monkeypatch.setattr(inference, "extract_audio_segment_np", fetch)
    items = [(SPEAKER_ID, {"start": s, "end": e}) for s, e in python_windows(case)]
    service = _ScriptedService(case["window_probs"])
    probs, counts = inference._run_gender_inference_parallel(
        "src", items, cast("SpeakerAttributeService", service)
    )
    speaker = SimpleNamespace(
        id=SPEAKER_ID,
        predicted_gender=None,
        attribute_confidence=None,
        attributes_predicted_at=None,
    )
    task._store_gender_results(cast("list[Speaker]", [speaker]), probs, counts)
    if speaker.predicted_gender is None:
        return None
    clips = counts[SPEAKER_ID]
    return {
        "label": speaker.predicted_gender,
        "confidence": probs[SPEAKER_ID][speaker.predicted_gender] / clips,
        "windows": clips,
    }


def _cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(FIXTURE.read_text())["cases"]
    return cases


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c["name"])
def test_the_fixture_is_what_python_does(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch):
    assert python_windows(case) == [tuple(w) for w in case["expected_windows"]]
    got = python_verdict(case, monkeypatch)
    if case["expected"] is None:
        assert got is None
    else:
        assert got is not None
        assert got["label"] == case["expected"]["label"]
        assert got["windows"] == case["expected"]["windows"]
        assert got["confidence"] == pytest.approx(case["expected"]["confidence"], abs=1e-12)
