"""Speaker bank storage (plan A.4.3): no overwrite, verify names every problem, rows match tensors."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import bank
from speaker_bank import keys
from speaker_bank import store
from speaker_bank.errors import BankError

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "speaker_bank"


def _key_doc(kind="turn"):
    identity = {
        "producer": "reference",
        "kind": kind,
        "embedding_model": keys.model_ref("m", "repo", "rev", {"w.bin": "a" * 64}),
        "segmentation": keys.reference_segmentation("ot-speaker-bank-labels/v1"),
        "policy": keys.make_policy("turn", normalisation="l2", math="fp32", execution="cpu"),
    }
    return keys.key_document(identity, stages_available=["vectors"], provenance={})


def _row(index, doc):
    return {
        "row": index,
        "kind": doc["identity"]["kind"],
        "key_id": doc["key_id"],
        "dataset": "ami",
        "split": "test",
        "recording_id": "ES2004a",
        "recording_sha256": "f" * 64,
    }


@pytest.fixture
def bank_files(tmp_path):
    """A bank with one key set: KEY.json, one tensor file and its rows, plus a manifest."""
    layout = store.Layout(tmp_path / "bank")
    doc = _key_doc()
    store.publish(layout, layout.key_json(doc["key_id"]), store.dump_json(doc))
    tensors = {"vectors": np.arange(6, dtype=np.float32).reshape(3, 2)}
    st_path = layout.recording_file(doc["key_id"], "ami", "ES2004a", "safetensors")
    store.publish(
        layout, st_path, store.tensors_bytes(tensors, store.rows_schema_header(doc["key_id"]))
    )
    rows_path = layout.recording_file(doc["key_id"], "ami", "ES2004a", "rows.jsonl")
    store.publish(layout, rows_path, store.dump_jsonl([_row(i, doc) for i in range(3)]))
    manifest, keys_path = tmp_path / "bank.sha256", tmp_path / "keys.json"
    store.append_manifest(layout, manifest, keys_path)
    return layout, manifest, keys_path, st_path, rows_path


def test_publish_refuses_to_overwrite_different_bytes(tmp_path):
    layout = store.Layout(tmp_path)
    target = tmp_path / "labels" / "ami" / "x.labels.jsonl"
    assert store.publish(layout, target, b"one\n") is True
    with pytest.raises(BankError, match="refusing to overwrite"):
        store.publish(layout, target, b"two\n")
    assert target.read_bytes() == b"one\n"


def test_publish_of_identical_bytes_is_a_no_op(tmp_path):
    layout = store.Layout(tmp_path)
    target = tmp_path / "labels" / "ami" / "x.labels.jsonl"
    store.publish(layout, target, b"one\n")
    assert store.publish(layout, target, b"one\n") is False


def test_a_clean_bank_verifies(bank_files):
    layout, manifest, keys_path, *_ = bank_files
    assert store.verify(layout, manifest, keys_path) == []
    assert (
        bank.main(
            ["--root", str(layout.root), "--manifest", str(manifest), "--keys", str(keys_path)]
        )
        == 0
    )


def test_verify_names_a_flipped_byte_a_missing_file_and_an_unlisted_file(bank_files):
    layout, manifest, keys_path, st_path, rows_path = bank_files
    flipped = bytearray(st_path.read_bytes())
    flipped[-1] ^= 0x01
    st_path.write_bytes(bytes(flipped))
    rows_path.unlink()
    stray = layout.recording_file(_key_doc()["key_id"], "ami", "EN2002a", "rows.jsonl")
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_bytes(b"{}\n")
    problems = store.verify(layout, manifest, keys_path)
    assert f"MISMATCH {layout.relative(st_path)}" in problems
    assert f"MISSING {layout.relative(rows_path)}" in problems
    assert f"NOT PINNED {layout.relative(stray)}" in problems
    argv = ["--root", str(layout.root), "--manifest", str(manifest), "--keys", str(keys_path)]
    assert bank.main([*argv, "verify"]) == 1


def test_verify_can_be_limited_to_one_key_set(bank_files):
    layout, manifest, keys_path, st_path, _ = bank_files
    key_id = _key_doc()["key_id"]
    st_path.write_bytes(b"corrupt")
    assert store.verify(layout, manifest, keys_path, prefixes=("sets/ffffffffffffffff/",)) == []
    problems = store.verify(layout, manifest, keys_path, prefixes=(f"sets/{key_id}/",))
    assert problems == [f"MISMATCH {layout.relative(st_path)}"]


def test_pinning_never_rewrites_an_existing_line(bank_files):
    layout, manifest, keys_path, st_path, _ = bank_files
    before = manifest.read_text()
    st_path.write_bytes(b"corrupt")
    with pytest.raises(BankError, match="pinned files changed"):
        store.append_manifest(layout, manifest, keys_path)
    assert manifest.read_text() == before


def test_pinning_adds_new_files_only(bank_files):
    layout, manifest, keys_path, *_ = bank_files
    before = store.read_manifest(manifest)
    extra = layout.labels("ami", "ES2004a")
    store.publish(layout, extra, b"{}\n")
    assert store.append_manifest(layout, manifest, keys_path) == [layout.relative(extra)]
    after = store.read_manifest(manifest)
    assert {k: v for k, v in after.items() if k in before} == before
    assert after[layout.relative(extra)] == hashlib.sha256(b"{}\n").hexdigest()


def test_a_tampered_pinned_file_stops_an_export(bank_files):
    layout, manifest, _, st_path, _ = bank_files
    st_path.write_bytes(b"corrupt")
    with pytest.raises(BankError, match="MISMATCH"):
        store.refuse_tampered(layout, manifest, [st_path])


def test_rows_beyond_the_tensor_are_rejected():
    doc = _key_doc()
    tensors = {"vectors": np.zeros((2, 2), np.float32)}
    with pytest.raises(BankError, match="outside tensor"):
        store.validate_rows([_row(0, doc), _row(2, doc)], tensors, doc)


def test_every_vector_needs_exactly_one_row():
    doc = _key_doc()
    tensors = {"vectors": np.zeros((2, 2), np.float32)}
    with pytest.raises(BankError, match="every vector needs one row"):
        store.validate_rows([_row(0, doc)], tensors, doc)
    with pytest.raises(BankError, match="duplicate"):
        store.validate_rows([_row(0, doc), _row(0, doc)], tensors, doc)


def test_rows_of_another_key_are_rejected():
    doc = _key_doc()
    other = {**_row(0, doc), "key_id": "0" * 16}
    with pytest.raises(BankError, match="do not match the key"):
        store.validate_rows([other], {"vectors": np.zeros((1, 2), np.float32)}, doc)


def test_the_python_written_format_fixture_round_trips_bit_equal():
    """Six real ES2004a turns as rows; placeholder vectors (the round trip tests the container).

    ``vectors[i][j] = i * 256 + j`` (f32), ``window_count = 1..6`` (u16), ``quality = i / 4`` (f32).
    """
    tensors, metadata = store.read_tensors(_FIXTURES / "py_written.safetensors")
    assert tensors["vectors"].tobytes() == np.arange(6 * 256, dtype=np.float32).tobytes()
    assert tensors["window_count"].tolist() == [1, 2, 3, 4, 5, 6]
    assert tensors["quality"].tolist() == [0.0, 0.25, 0.5, 0.75, 1.0, 1.25]
    assert metadata["schema"] == "ot-speaker-bank-rows/v1"
    doc = json.loads((_FIXTURES / "py_written.KEY.json").read_text())
    rows = store.parse_jsonl((_FIXTURES / "py_written.rows.jsonl").read_bytes())
    store.validate_rows(rows, tensors, doc)
    assert metadata["key_id"] == doc["key_id"]


def test_one_content_serializes_to_one_byte_form_and_republishes_as_a_no_op(tmp_path):
    """safetensors writes the header metadata in HashMap order, different from call to call.

    Before the canonical header, identical content had two byte forms, so ``publish`` refused a
    re-publish of the same key's recording with "different bytes" about half the time.
    """
    tensors = {"vectors": np.arange(8, dtype=np.float32).reshape(2, 4)}
    metadata = {
        **store.rows_schema_header("k" * 16),
        "recording_id": "ES2004a",
        "recording_sha256": "f" * 64,
    }
    forms = {store.tensors_bytes(tensors, metadata) for _ in range(64)}
    assert len(forms) == 1

    layout = store.Layout(tmp_path / "bank")
    path = layout.recording_file("k" * 16, "ami", "ES2004a", "safetensors")
    assert store.publish(layout, path, store.tensors_bytes(tensors, metadata)) is True
    for _ in range(16):
        assert store.publish(layout, path, store.tensors_bytes(tensors, metadata)) is False
    read, meta = store.read_tensors(path)
    assert read["vectors"].tobytes() == tensors["vectors"].tobytes()
    assert meta == metadata
