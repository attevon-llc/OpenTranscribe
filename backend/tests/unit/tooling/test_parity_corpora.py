"""Parity corpus manifests are generated from the NAS MANIFEST.tsv and never hand-edited."""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[4]
_CORPUS_DIR = _ROOT / "docs" / "results" / "benchmark-corpus"
_MANIFEST_TSV = Path("/mnt/nas/datasets/speech/MANIFEST.tsv")

_EXPECTED_COUNTS = {
    "parity_ami_test16.json": 16,
    "parity_icsi_s8.json": 8,
    "parity_full.json": 171 + 75,
    "parity_ladder.json": 5,
    "parity_karpathy.json": 1,
    "parity_karpathy_10m.json": 1,
}


def _gate_families() -> tuple[str, ...]:
    """The families ``scripts/bench/parity_gate.py`` accepts: the one list, so the two cannot drift."""
    spec = importlib.util.spec_from_file_location(
        "parity_gate", _ROOT / "scripts" / "bench" / "parity_gate.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # @dataclass resolves its module through sys.modules
    spec.loader.exec_module(module)
    families: tuple[str, ...] = module.FAMILIES
    return families


def _load(name: str) -> dict:
    corpus: dict = json.loads((_CORPUS_DIR / name).read_text())
    return corpus


@pytest.mark.parametrize(("name", "count"), sorted(_EXPECTED_COUNTS.items()))
def test_manifest_has_expected_size_and_upload_fields(name, count):
    corpus = _load(name)
    files = corpus["files"]
    assert len(files) == count
    for entry in files:
        # benchmark_parallel.py --corpus-file reads exactly these keys.
        assert {"uuid", "filename", "duration_s", "size_mb", "tier"} <= entry.keys()
        assert len(entry["sha256"]) == 64
        assert entry["recording_id"]
    ids = [e["recording_id"] for e in files]
    assert len(set(ids)) == len(ids)


def test_icsi_subset_follows_the_recorded_rule():
    icsi = _load("parity_icsi_s8.json")
    full_icsi = sorted(
        e["recording_id"] for e in _load("parity_full.json")["files"] if e["dataset"] == "icsi"
    )
    assert [e["recording_id"] for e in icsi["files"]] == full_icsi[0::9][:8]
    assert "every 9th" in icsi["rule"]


def test_ami_subset_is_the_test_split():
    assert {e["split"] for e in _load("parity_ami_test16.json")["files"]} == {"test"}


def test_licence_and_citation_are_recorded_on_meeting_corpora():
    for name in ("parity_ami_test16.json", "parity_icsi_s8.json", "parity_full.json"):
        corpus = _load(name)
        assert corpus["licence"] == "CC BY 4.0"
        assert "Carletta" in corpus["citation"] or "Janin" in corpus["citation"]


@pytest.mark.skipif(not _MANIFEST_TSV.exists(), reason="/mnt/nas not mounted (CI)")
@pytest.mark.parametrize(
    "name", ["parity_ami_test16.json", "parity_icsi_s8.json", "parity_full.json"]
)
def test_corpora_manifests_match_manifest_tsv(name):
    with _MANIFEST_TSV.open() as fh:
        rows = {(r["dataset"], r["meeting_id"]): r for r in csv.DictReader(fh, delimiter="\t")}
    entries = _load(name)["files"]
    mismatches = [
        e["recording_id"]
        for e in entries
        if e["sha256"] != rows[(e["dataset"], e["recording_id"])]["sha256"]
        or e["filename"] != rows[(e["dataset"], e["recording_id"])]["audio_path"]
        or abs(e["duration_s"] - float(rows[(e["dataset"], e["recording_id"])]["duration_s"]))
        > 1e-3
    ]
    assert len(entries) == _EXPECTED_COUNTS[name]
    assert mismatches == []


def test_thresholds_file_is_well_formed():
    thresholds = json.loads((_CORPUS_DIR / "parity_thresholds.json").read_text())
    assert thresholds["schema"] == "ot-parity-thresholds/v1"
    for key, rule in thresholds["metrics"].items():
        assert rule["family"] in _gate_families()
        # The native Whisper groups are `wn.<set>.<mode>.<metric>`, family whisper (gated with
        # parity_gate.py --key-prefix), the VAD-source rows `sx2.<row>.<metric>` and the
        # INT8 rows `qz.whisper_i8.<metric>`, also family whisper, the per-model rows
        # `mp.<target>.<metric>` and the voiceprint gender head rows `sx1.<row>`, both family model, the voiceprint-space rows
        # `sx3.<row>.<metric>` and `sx4.<row>.<metric>` and the lite-parity rows `lite.<group>.<metric>`,
        # family voiceprint (the vendor-turn rows E-5 and E-6 are family diar), and the speaker-bank rows `bank.<set>.<metric>`, family diar;
        # every other rule is keyed `<family>.<metric>`.
        assert (
            key.startswith(rule["family"] + ".")
            or (rule["family"] == "whisper" and key.startswith(("wn.", "sx2.", "qz.")))
            or (rule["family"] == "model" and key.startswith(("mp.", "sx1.")))
            or (rule["family"] == "voiceprint" and key.startswith(("sx3.", "sx4.", "lite.")))
            or (rule["family"] == "diar" and key.startswith(("bank.", "sx4.")))
        )
        assert rule["direction"] in {"lower_is_better", "higher_is_better"}
        assert ("max_delta_abs" in rule) or ("bound" in rule)


def test_every_gate_family_has_a_rule():
    """A family the gate accepts but no rule names would exit 2 (input error) on every use."""
    thresholds = json.loads((_CORPUS_DIR / "parity_thresholds.json").read_text())
    used = {rule["family"] for rule in thresholds["metrics"].values()}
    assert used == set(_gate_families())


def test_wn_rows_name_the_metrics_their_producers_write():
    """A rule whose baseline file or metric cannot exist would turn a leg into an input error."""
    rules = json.loads((_CORPUS_DIR / "parity_thresholds.json").read_text())["metrics"]
    wn = {k: r for k, r in rules.items() if k.startswith("wn.")}
    assert len(wn) >= 40
    for key, rule in wn.items():
        assert key.endswith("." + rule["metric"]), key
        if "baseline" in rule:
            path, _, name = rule["baseline"].partition("#")
            assert path.startswith("docs/results/benchmarks/v080/wn/"), key
            assert name, key
    groups = {k.rsplit(".", 1)[0] for k in wn}
    assert {"wn.ami_test16.greedy", "wn.ami_test16.beam5", "wn.karpathy_10m.beam5"} <= groups


def test_karpathy_manifests_are_acceptance_only_and_name_their_labels():
    for name in ("parity_karpathy.json", "parity_karpathy_10m.json"):
        corpus = _load(name)
        assert corpus["gate_tier"] == "A"
        assert "never tuned" in corpus["note"] or "nothing is tuned" in corpus["note"]
        (entry,) = corpus["files"]
        assert entry["reference_rttm"] == "reference.rttm"
        assert entry["reference_words"] == "reference.words.json"
    assert _load("parity_karpathy_10m.json")["files"][0]["duration_s"] == 600.0
