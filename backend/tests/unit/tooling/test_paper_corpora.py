"""The paper run's manifests are subsets of the parity corpora, picked by a recorded rule."""

from __future__ import annotations

import json
from pathlib import Path

_CORPUS_DIR = Path(__file__).resolve().parents[4] / "docs" / "results" / "benchmark-corpus"


def _load(name: str) -> dict:
    corpus: dict = json.loads((_CORPUS_DIR / name).read_text())
    return corpus


def _ids(name: str) -> list[str]:
    return [e["recording_id"] for e in _load(name)["files"]]


def test_ami8_is_every_other_recording_of_the_test_split():
    assert _ids("paper_tonight_ami8.json") == sorted(_ids("parity_ami_test16.json"))[0::2]
    assert "every other" in _load("paper_tonight_ami8.json")["rule"]


def test_icsi4_is_every_other_recording_of_the_icsi_subset():
    assert _ids("paper_tonight_icsi4.json") == sorted(_ids("parity_icsi_s8.json"))[0::2]


def test_timing_set_is_inside_the_accuracy_sets_and_names_its_rule():
    accuracy = set(_ids("paper_tonight_ami8.json")) | set(_ids("paper_tonight_icsi4.json"))
    timing = _load("paper_timing_t3.json")
    assert set(_ids("paper_timing_t3.json")) <= accuracy
    assert [e["recording_id"] for e in timing["files"]] == ["IS1009a", "ES2004a", "Bro011"]
    assert round(sum(e["duration_s"] for e in timing["files"])) == 4156
    assert "shortest recording of paper_tonight_icsi4" in timing["rule"]


def test_paper_manifests_keep_the_upload_fields_licence_and_baseline3_overlap():
    for name in ("paper_tonight_ami8.json", "paper_tonight_icsi4.json", "paper_timing_t3.json"):
        corpus = _load(name)
        assert corpus["licence"] == "CC BY 4.0"
        assert "Carletta" in corpus["citation"]
        for entry in corpus["files"]:
            assert {"uuid", "filename", "duration_s", "size_mb", "tier", "sha256"} <= entry.keys()
    baseline3_meetings = {"ES2004a", "IS1009a"}
    assert baseline3_meetings <= set(_ids("paper_tonight_ami8.json"))


def test_timing_set_t8_is_the_plan_section_3_1_recordings_copied_from_the_parity_corpora():
    t8 = _load("paper_timing_t8.json")
    assert [e["recording_id"] for e in t8["files"]] == [
        "ES2004a",
        "IS1009a",
        "EN2002a",
        "TS3003a",
        "Bro011",
        "Bmr013",
        "Bdb001",
    ]
    assert t8["total_audio_h"] == 3.815
    source = {}
    for name in ("parity_ami_test16.json", "parity_icsi_s8.json"):
        source.update({e["recording_id"]: e for e in _load(name)["files"]})
    assert all(source[e["recording_id"]] == e for e in t8["files"])
    assert {e["dataset"] for e in t8["files"]} == {
        "ami",
        "icsi",
    }  # licence-cleared data only (7f4193ac7)
