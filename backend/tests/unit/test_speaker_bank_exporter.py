"""Export computes only the missing keys, never overwrites, and refuses a tampered bank."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import catalog
from speaker_bank import exporter
from speaker_bank import keys
from speaker_bank import store
from speaker_bank.errors import BankError
from speaker_bank.producers.base import Product

_RTTM = Path(__file__).resolve().parents[1] / "fixtures" / "speaker_bank" / "ES2004a.head.rttm"


class CountingProducer:
    """A scripted producer: fixed vectors per recording, counting how often it is asked."""

    name = "reference"
    kinds = ("turn",)
    extras: dict[str, tuple[str, ...]] = {"turn": ()}

    def __init__(self, weights: str = "a" * 64) -> None:
        self.weights = weights
        self.calls = 0

    def key_document(self, kind: str) -> dict[str, Any]:
        identity = {
            "producer": self.name,
            "kind": kind,
            "embedding_model": keys.model_ref("m", "repo", "rev", {"w.bin": self.weights}),
            "segmentation": keys.reference_segmentation("ot-speaker-bank-labels/v1"),
            "policy": keys.make_policy("turn", normalisation="l2", math="fp32", execution="cpu"),
        }
        doc: dict[str, Any] = keys.key_document(
            identity, stages_available=["vectors"], provenance={"host": "t"}
        )
        return doc

    def produce(self, recording, labels, kinds):
        self.calls += 1
        n = len(labels)
        rows = [{"row": i, "turn_id": r["turn_id"]} for i, r in enumerate(labels)]
        return {"turn": Product({"vectors": np.ones((n, 4), np.float32) * self.calls}, rows)}


@pytest.fixture
def recording():
    return catalog.Recording("ami", "ES2004a", "test", Path("x.wav"), "f" * 64, 1049.0, _RTTM)


@pytest.fixture
def bank(tmp_path, recording):
    layout = store.Layout(tmp_path / "bank")
    manifest, keys_path = tmp_path / "bank.sha256", tmp_path / "keys.json"
    exporter.export_labels(layout, manifest, [recording], log=lambda _: None)
    return layout, manifest, keys_path


def test_only_missing_pairs_are_computed(bank, recording):
    layout, manifest, _ = bank
    producer = CountingProducer()
    first = exporter.export_producer(layout, manifest, producer, [recording], log=lambda _: None)
    second = exporter.export_producer(layout, manifest, producer, [recording], log=lambda _: None)
    assert producer.calls == 1
    assert len(first.written) == 2 and second.written == [] and len(second.skipped) == 2


def test_a_new_model_is_a_new_key_set_beside_the_old_one(bank, recording):
    layout, manifest, _ = bank
    old, new = CountingProducer("a" * 64), CountingProducer("b" * 64)
    exporter.export_producer(layout, manifest, old, [recording], log=lambda _: None)
    exporter.export_producer(layout, manifest, new, [recording], log=lambda _: None)
    assert old.key_document("turn")["key_id"] != new.key_document("turn")["key_id"]
    assert len(list((layout.root / "sets").glob("*/KEY.json"))) == 2
    assert old.calls == 1 and new.calls == 1


def test_a_pinned_file_that_changed_stops_the_export(bank, recording):
    layout, manifest, keys_path = bank
    producer = CountingProducer()
    exporter.export_producer(layout, manifest, producer, [recording], log=lambda _: None)
    store.append_manifest(layout, manifest, keys_path)
    key_id = producer.key_document("turn")["key_id"]
    path = layout.recording_file(key_id, "ami", "ES2004a", "safetensors")
    path.write_bytes(b"tampered")
    with pytest.raises(BankError, match="MISMATCH"):
        exporter.export_producer(layout, manifest, producer, [recording], log=lambda _: None)
    assert producer.calls == 1


def test_a_partial_file_set_is_never_completed_by_overwriting(bank, recording):
    layout, manifest, _ = bank
    producer = CountingProducer()
    exporter.export_producer(layout, manifest, producer, [recording], log=lambda _: None)
    key_id = producer.key_document("turn")["key_id"]
    layout.recording_file(key_id, "ami", "ES2004a", "rows.jsonl").unlink()
    with pytest.raises(BankError, match="some files exist"):
        exporter.export_producer(layout, manifest, producer, [recording], log=lambda _: None)


def test_labels_are_written_once_and_never_rebuilt(bank, recording):
    layout, manifest, _ = bank
    path = layout.labels("ami", "ES2004a")
    before = path.read_bytes()
    report = exporter.export_labels(layout, manifest, [recording], log=lambda _: None)
    assert report.written == [] and path.read_bytes() == before
