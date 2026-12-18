"""System speaker to reference participant mapping, on real ES2004a labels."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import labels
from speaker_bank.catalog import Recording
from speaker_bank.producers.mapping import map_speakers
from speaker_bank.producers.v070_pyannote import speaker_product
from speaker_bank.producers.v070_pyannote import unit_rows

_RTTM = Path(__file__).resolve().parents[2] / "fixtures" / "speaker_bank" / "ES2004a.head.rttm"


@pytest.fixture(scope="module")
def reference_rows():
    rec = Recording("ami", "ES2004a", "test", Path("x.wav"), "f" * 64, 1049.0, _RTTM)
    return labels.build_labels(rec, _RTTM.read_text())


def test_a_relabelled_copy_of_the_reference_maps_back_perfectly(reference_rows):
    names = {
        "FEE013": "SPEAKER_00",
        "FEE016": "SPEAKER_01",
        "MEE014": "SPEAKER_02",
        "MEO015": "SPEAKER_03",
    }
    turns = [(r["start_s"], r["end_s"], names[r["ref_speaker"]]) for r in reference_rows]
    mapping = map_speakers(turns, reference_rows)
    assert {k: v["ref_speaker"] for k, v in mapping.items()} == {v: k for k, v in names.items()}
    assert all(v["participant_id"] == f"ami:{v['ref_speaker']}" for v in mapping.values())
    assert all(0.0 < v["purity"] <= 1.0 for v in mapping.values())


def test_a_speaker_merging_two_participants_has_lower_purity(reference_rows):
    turns = [(r["start_s"], r["end_s"], "SPEAKER_00") for r in reference_rows]
    only = map_speakers(turns, reference_rows)["SPEAKER_00"]
    assert only["purity"] < 0.6


def test_a_speaker_with_no_reference_speech_maps_to_nobody(reference_rows):
    info = map_speakers([(5000.0, 5002.0, "SPEAKER_09")], reference_rows)["SPEAKER_09"]
    assert info["participant_id"] is None and info["overlap_s"] == 0.0


def test_speaker_product_normalises_centroids_and_drops_zero_rows(reference_rows):
    centroids = np.asarray([[3.0, 4.0] + [0.0] * 254, [0.0] * 256], dtype=np.float32)
    turns = [(r["start_s"], r["end_s"], "SPEAKER_00") for r in reference_rows[:5]]
    product = speaker_product(["SPEAKER_00", "SPEAKER_01"], centroids, turns, reference_rows)
    assert product.tensors["vectors"].shape == (1, 256)
    assert float(np.linalg.norm(product.tensors["vectors"][0])) == pytest.approx(1.0, abs=1e-6)
    assert [r["sys_speaker"] for r in product.rows] == ["SPEAKER_00"]
    assert unit_rows(centroids)[1].tolist() == [0.0] * 256
