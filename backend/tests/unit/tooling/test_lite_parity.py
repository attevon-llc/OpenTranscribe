"""Lite parity (CPU voiceprints in the GPU space): the pre-registered bars and the item planner.

The bars are the ``lite.*`` rules of ``parity_thresholds.json``; ``parity_gate.py`` applies them
to what ``space.py`` writes. These tests hold each rule to its direction and its edge, so a run
can only pass where the written threshold says it passes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import parity_gate
from lite_parity import find_key
from lite_parity import plan_items
from parity.report import metric
from parity.report import score_document
from parity.schema import VENDOR_ITEMS_SCHEMA
from speaker_bank.catalog import Recording

_THRESHOLDS = (
    _SCRIPTS.parents[1] / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
)
_APP_HIGH = 0.75  # backend/app/core/constants/speaker_matching.py SPEAKER_CONFIDENCE_HIGH


def _gate(tmp_path: Path, prefix: str, **metrics: float) -> int:
    doc = score_document("voiceprint", "t", {k: metric(v, 9) for k, v in metrics.items()}, {}, {})
    scores = tmp_path / "scores.json"
    scores.write_text(json.dumps(doc))
    code, _ = parity_gate.run(scores, _THRESHOLDS, "voiceprint", prefix)
    return int(code)


def test_the_same_speaker_bar_is_the_apps_auto_accept_band() -> None:
    from app.core.constants.speaker_matching import SPEAKER_CONFIDENCE_HIGH

    rules = json.loads(_THRESHOLDS.read_text())["metrics"]
    assert SPEAKER_CONFIDENCE_HIGH == _APP_HIGH
    assert rules["lite.pair.min_cosine"]["bound"] == SPEAKER_CONFIDENCE_HIGH
    assert rules["lite.pair.diff_max"]["bound"] < SPEAKER_CONFIDENCE_HIGH
    assert rules["lite.control.diff_max"]["bound"] == rules["lite.pair.diff_max"]["bound"]


@pytest.mark.parametrize(
    ("same", "different", "expected"),
    [
        (0.93, 0.41, 0),  # well inside both bars
        (_APP_HIGH, 0.7499, 0),  # both edges: a same pair at the band, a different pair just under
        (0.7499, 0.41, 1),  # a same-speaker pair the app would not auto-accept
        (0.93, _APP_HIGH, 1),  # a different participant the app WOULD auto-accept
    ],
)
def test_the_pair_rows_bite_at_their_edges(
    tmp_path: Path, same: float, different: float, expected: int
) -> None:
    code = _gate(tmp_path, "lite.pair.", pair_min_cosine=same, sep_diff_max=different)
    assert code == expected


@pytest.mark.parametrize(("value", "expected"), [(0.99995, 0), (0.999, 0), (0.9985, 1)])
def test_the_device_row_holds_the_cpu_kernels_to_the_s4_bar(
    tmp_path: Path, value: float, expected: int
) -> None:
    assert _gate(tmp_path, "lite.device.", pair_min_cosine=value) == expected


@pytest.mark.parametrize(("value", "expected"), [(0, 0), (1, 1)])
def test_one_changed_decision_fails(tmp_path: Path, value: int, expected: int) -> None:
    assert _gate(tmp_path, "lite.decisions.", decision_mismatches=value) == expected


def test_the_control_uses_the_same_different_speaker_bar(tmp_path: Path) -> None:
    assert _gate(tmp_path, "lite.control.", sep_diff_max=0.7) == 0
    assert _gate(tmp_path, "lite.control.", sep_diff_max=0.76) == 1


def test_a_missing_metric_is_an_input_error_never_a_pass(tmp_path: Path) -> None:
    with pytest.raises(parity_gate.InputError, match="sep_diff_max"):
        _gate(tmp_path, "lite.pair.", pair_min_cosine=0.9)


def _rec() -> Recording:
    return Recording("ami", "R1", "test", Path("x.wav"), "f" * 64, 120.0, Path("x.rttm"))


def _labels() -> list[dict]:
    return [
        {"participant_id": "ami:P0", "ref_speaker": "P0", "start_s": 0.0, "end_s": 40.0},
        {"participant_id": "ami:P1", "ref_speaker": "P1", "start_s": 40.0, "end_s": 80.0},
    ]


def _select(segments):
    out: dict[str, list[tuple[float, float]]] = {}
    for label, a, b in segments:
        if b - a >= 0.5:
            out.setdefault(label, []).append((a, b))
    return out


def test_the_plan_has_one_voiceprint_item_per_system_speaker_with_its_mapping() -> None:
    turns = [
        (0.0, 30.0, "SPEAKER_00"),
        (30.0, 40.0, "SPEAKER_01"),  # P0 speaking, but the diarizer called it SPEAKER_01
        (40.0, 80.0, "SPEAKER_01"),
        (80.0, 80.2, "SPEAKER_02"),  # under the 0.5 s floor: no window, so no item
    ]
    plan = plan_items.plan_recording(_rec(), turns, _labels(), chunk_key="k" * 16, select=_select)
    assert plan["schema"] == VENDOR_ITEMS_SCHEMA
    assert plan["recording_id"] == "R1" and plan["recipe"] == "system:" + "k" * 16
    assert [(i["item_id"], i["kind"], i["participant"]) for i in plan["items"]] == [
        ("SPEAKER_00", "voiceprint", "SPEAKER_00"),
        ("SPEAKER_01", "voiceprint", "SPEAKER_01"),
    ]
    assert plan["items"][1]["windows"] == [[30.0, 40.0], [40.0, 80.0]]
    one = plan["participants"]["SPEAKER_01"]
    assert one["sys_speaker"] == "SPEAKER_01" and one["participant_id"] == "ami:P1"
    assert one["purity"] == pytest.approx(0.8)  # 40 of its 50 s are P1's
    assert plan["participants"]["SPEAKER_00"]["purity"] == pytest.approx(1.0)
    assert plan["participants"]["SPEAKER_02"]["speech_s"] == 0.0


def _key(root: Path, key_id: str, identity: dict) -> None:
    (root / "sets" / key_id).mkdir(parents=True)
    (root / "sets" / key_id / "KEY.json").write_text(json.dumps({"identity": identity}))


def _embed_identity(execution: str, segmentation: dict) -> dict:
    policy = {"execution": execution, "math": "fp32" if execution == "cpu" else "tf32"}
    return {
        "producer": "rust-embed",
        "kind": "speaker",
        "policy": policy,
        "segmentation": segmentation,
    }


def test_find_key_tells_the_cpu_leg_from_the_gpu_leg(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    system = {"kind": "system", "chunk_key_id": "a" * 16}
    _key(tmp_path, "c" * 16, _embed_identity("cpu", system))
    _key(tmp_path, "d" * 16, _embed_identity("cuda", system))
    _key(tmp_path, "e" * 16, _embed_identity("cpu", {"kind": "vendor-sim", "recipe": "clean"}))
    base = ["--root", str(tmp_path), "--producer", "rust-embed"]
    assert find_key.main([*base, "--execution", "cpu", "--segmentation", "system:" + "a" * 16]) == 0
    assert capsys.readouterr().out.strip() == "c" * 16
    assert find_key.main([*base, "--segmentation", "vendor-sim:clean"]) == 0
    assert capsys.readouterr().out.strip() == "e" * 16
    assert find_key.main([*base, "--execution", "cpu"]) == find_key.EXIT_AMBIGUOUS
    assert find_key.main([*base, "--execution", "cuda", "--math", "fp32"]) == find_key.EXIT_NONE
