"""The committed synthetic-Whisper oracle fixtures (WN lane LN-A) are intact and agree with each other.

They are the CI reference for the host model and beam search, so a silently regenerated or damaged
fixture must fail here: checksums, shapes, the FP16-exact inputs, and the two oracles (`transformers`
and CTranslate2) reproducing each other's greedy decode.
"""

from __future__ import annotations

import hashlib
import json
import struct
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_FIXTURES = _REPO / "engine" / "crates" / "ot-whisper" / "tests" / "fixtures" / "synth"
_DIR = _REPO / "scripts" / "bench" / "wn_oracle"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import wn_common

pytestmark = pytest.mark.skipif(not _FIXTURES.is_dir(), reason="synthetic fixtures not generated")


def _safetensors_header(path: Path) -> dict:
    with path.open("rb") as fh:
        (length,) = struct.unpack("<Q", fh.read(8))
        header: dict = json.loads(fh.read(length))
    return header


@pytest.mark.parametrize("part", ["model", "transformers", "ct2"])
def test_every_file_matches_its_manifest(part: str) -> None:
    directory = _FIXTURES / part
    listed = {}
    for line in (directory / "MANIFEST.sha256").read_text().splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    files = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()}
    assert set(listed) == files - {"MANIFEST.sha256"}
    for name, digest in listed.items():
        assert hashlib.sha256((directory / name).read_bytes()).hexdigest() == digest, name


def test_the_model_has_the_designed_shape() -> None:
    config = json.loads((_FIXTURES / "model" / "config.json").read_text())
    assert (config["d_model"], config["encoder_layers"], config["decoder_layers"]) == (128, 2, 2)
    assert (config["num_mel_bins"], config["vocab_size"], config["max_source_positions"]) == (
        80,
        2048,
        1500,
    )
    generation = json.loads((_FIXTURES / "model" / "generation_config.json").read_text())
    assert generation["alignment_heads"] == [[1, 0], [1, 1]]
    layout = wn_common.synth_layout()
    assert generation["no_timestamps_token_id"] == layout["no_timestamps"]
    assert generation["lang_to_id"]["<|en|>"] == layout["languages"]["en"]
    tokenizer = json.loads((_FIXTURES / "model" / "tokenizer.json").read_text())
    vocab = {
        **tokenizer["model"]["vocab"],
        **{t["content"]: t["id"] for t in tokenizer["added_tokens"]},
    }
    assert len(vocab) == 2048
    assert all(vocab[name] == idx for name, idx in layout["ids"].items())


def test_inputs_are_the_fp16_exact_features_the_scripts_regenerate() -> None:
    np = pytest.importorskip("numpy")
    path = _FIXTURES / "transformers" / "inputs.safetensors"
    header = _safetensors_header(path)
    assert header["features"]["dtype"] == "F16" and header["features"]["shape"] == [8, 80, 3000]
    start, end = header["features"]["data_offsets"]
    offset = 8 + struct.unpack("<Q", path.read_bytes()[:8])[0]
    stored = np.frombuffer(path.read_bytes()[offset + start : offset + end], dtype="<f2").reshape(
        8, 80, 3000
    )
    assert np.array_equal(stored, wn_common.synth_features().astype("<f2"))
    valid = np.frombuffer(
        path.read_bytes()[offset + header["valid_frames"]["data_offsets"][0] :][:32], dtype="<i4"
    )
    assert tuple(valid) == wn_common.SYNTH_VALID_FRAMES
    assert not stored[2, :, 1800:].any(), "frames after the valid ones are zero padding"


def test_activations_cover_every_stage_of_the_full_input() -> None:
    names = set(_safetensors_header(_FIXTURES / "transformers" / "activations.safetensors"))
    stages = {
        "conv1",
        "conv2",
        "enc_in",
        "enc_layer0_out",
        "enc_layer1_out",
        "enc_out",
        "dec_embed",
        "dec_layer0_out",
        "dec_layer1_out",
        "dec_out",
        "logits",
        "dec_cross_attn0",
        "dec_cross_attn1",
    }
    assert {f"input1.{s}" for s in stages} <= names
    assert {"enc_out_input2", "enc_out_input3", "enc_out_input4"} <= names


def _greedy_cases() -> list[dict]:
    doc = json.loads((_FIXTURES / "ct2" / "cases.json").read_text())
    return [c for c in doc["cases"] if c["option"] == "greedy"]


def test_the_two_oracles_decode_the_same_greedy_tokens() -> None:
    """CTranslate2 and `transformers` are independent engines; their FP32 greedy decodes must agree."""
    sequences = json.loads((_FIXTURES / "transformers" / "greedy.json").read_text())["sequences"]
    eot = wn_common.synth_layout()["eot"]
    cases = _greedy_cases()
    assert [c["input"] for c in cases] == list(range(8))
    for case in cases:
        reference = [t for t in sequences[case["input"]]["tokens"] if t != eot]
        got = case["sequences"][0]
        shared = min(len(got), len(reference))
        assert shared >= 4, case["input"]
        assert got[:shared] == reference[:shared], f"input {case['input']} diverges"
        if len(reference) < 40:  # the reference stopped on end-of-text, so CTranslate2 must too
            assert got == reference


def test_greedy_decodes_vary_and_some_end_early() -> None:
    sequences = json.loads((_FIXTURES / "transformers" / "greedy.json").read_text())["sequences"]
    lengths = [len(s["tokens"]) for s in sequences]
    assert len(set(lengths)) >= 4 and min(lengths) < 12 and max(lengths) == 40
    assert all(s["min_margin"] > 0.01 for s in sequences), "ties would make the oracle ambiguous"


def test_ct2_cases_cover_every_option_set_and_input() -> None:
    doc = json.loads((_FIXTURES / "ct2" / "cases.json").read_text())
    assert len(doc["option_sets"]) == 25 and len(doc["cases"]) == 200
    for name in doc["option_sets"]:
        assert sorted(c["input"] for c in doc["cases"] if c["option"] == name) == list(range(8)), (
            name
        )
    by_name = {n: [c for c in doc["cases"] if c["option"] == n] for n in doc["option_sets"]}
    assert all(len(c["sequences"]) == 3 for c in by_name["beam5_hyp3"])
    assert any(len(set(map(len, c["sequences"]))) > 1 for c in by_name["beam5_hyp3"])
    layout = wn_common.synth_layout()
    stamps = [
        t
        for c in by_name["greedy_timestamps"]
        for t in c["sequences"][0]
        if t >= layout["timestamp_begin"]
    ]
    assert stamps, "timestamp mode must emit timestamp tokens"
    assert not any(
        t >= layout["timestamp_begin"] for c in by_name["greedy"] for t in c["sequences"][0]
    )
    assert any(len(c["prompt"]) > 4 for c in by_name["greedy_hotwords"]), (
        "hotwords add the previous-text prompt"
    )
    assert len({len(c["sequences"][0]) for c in by_name["beam5_max12"]}) == 1, (
        "max_length truncates"
    )


def test_alignments_record_the_pairs_and_probabilities() -> None:
    doc = json.loads((_FIXTURES / "ct2" / "align.json").read_text())
    plain = [a for a in doc["alignments"] if a["variant"] == "plain"]
    assert [a["input"] for a in plain] == list(range(8))
    for item in plain:
        assert len(item["text_token_probs"]) == len(item["text_tokens"])
        assert item["alignments"][0] == [0, 0]
        assert all(0.0 <= p <= 1.0 for p in item["text_token_probs"])
    assert any(a["variant"] == "hotwords" for a in doc["alignments"])
