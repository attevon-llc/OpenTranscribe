"""The vendor-sim segmentation of the rust-embed producer: items planned from a timeline, embedded, stored."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import exporter
from speaker_bank import keys
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.paths import load_path
from speaker_bank.producers.rust_embed import RustEmbedProducer
from speaker_bank.producers.vendor_embed import VendorSimEmbedProducer
from vendor_sim import items
from vendor_sim.bankio import load_vendor_key
from vendor_sim.model import Participant
from vendor_sim.model import Timeline
from vendor_sim.model import dumps

_REVISION = "pyannote/speaker-diarization-community-1@rev1"


@dataclass
class _Result:
    ref: str
    status: str
    vector: tuple[float, ...] | None
    quality: float | None
    windows_used: int


@dataclass
class _Fingerprint:
    model_revision: str
    math: str = "fp32"


class _Engine:
    def __init__(self, revision: str = _REVISION) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []
        self.revision = revision

    def __call__(self, bucket, key, items_):
        self.calls.append((bucket, key, [i.ref for i in items_]))
        out = []
        for n, item in enumerate(items_):
            vec = np.random.default_rng(n).normal(size=256)
            out.append(
                _Result(item.ref, "ok", tuple(vec / np.linalg.norm(vec)), 0.9, len(item.windows))
            )
        return out, _Fingerprint(self.revision)


def _recording() -> Recording:
    return Recording("ami", "R1", "test", Path("x.wav"), "f" * 64, 100.0, Path("x.rttm"))


def _select(segments):
    return {label: [(a, b)] for label, a, b in segments if b - a >= 0.5}


def _items_tree(tmp_path: Path, slug: str = "room_A+B") -> Path:
    timeline = Timeline(
        "R1",
        "ami",
        100.0,
        "room:A+B",
        1,
        "0" * 64,
        (
            Participant("ami:A", ("ami:A", "ami:B"), ((0.0, 30.0),)),
            Participant("ami:C", ("ami:C",), ((40.0, 60.0),)),
        ),
    )
    root = tmp_path / "items"
    (root / slug).mkdir(parents=True)
    (root / slug / "R1.items.json").write_text(
        dumps(items.plan_items(timeline, select=_select, probes=3))
    )
    return root


def _producer(tmp_path: Path, engine: _Engine, slug: str = "room_A+B") -> VendorSimEmbedProducer:
    models = tmp_path / "models"
    models.mkdir(exist_ok=True)
    (models / "wespeaker-multimask-tail.safetensors").write_bytes(b"placeholder weights")
    return VendorSimEmbedProducer(
        store.Layout(tmp_path / "bank"),
        segmentation=f"vendor-sim:{slug}",
        items_dir=_items_tree(tmp_path, slug),
        models_dir=models,
        model_revision=_REVISION,
        bucket="media",
        device="cpu",
        math="fp32",
        embed=engine,
        device_probe=lambda: "cpu",
    )


def test_the_recipe_is_part_of_the_key(tmp_path: Path) -> None:
    one = _producer(tmp_path, _Engine(), "room_A+B").key_document("speaker")
    other = _producer(tmp_path, _Engine(), "shift_+0.5").key_document("speaker")
    models = tmp_path / "models"
    plain = RustEmbedProducer(
        store.Layout(tmp_path / "bank"),
        segmentation="reference-rttm",
        models_dir=models,
        model_revision=_REVISION,
        bucket="media",
        device="cpu",
        math="fp32",
    ).key_document("speaker")
    assert len({one["key_id"], other["key_id"], plain["key_id"]}) == 3
    assert keys.validate_key_document(one)["identity"]["segmentation"]["kind"] == "vendor-sim"


def test_only_a_named_recipe_is_a_vendor_sim_segmentation(tmp_path: Path) -> None:
    with pytest.raises(BankError, match="vendor-sim:<recipe slug>"):
        VendorSimEmbedProducer(
            store.Layout(tmp_path / "bank"),
            segmentation="vendor-sim:",
            items_dir=tmp_path,
            models_dir=None,
            model_revision=_REVISION,
            bucket="media",
            device="cpu",
            math="fp32",
        )


def test_every_planned_item_goes_to_the_engine_in_one_call(tmp_path: Path) -> None:
    engine = _Engine()
    product = _producer(tmp_path, engine).produce(_recording(), [], ["speaker"])["speaker"]
    assert len(engine.calls) == 1
    asked = engine.calls[0][2]
    assert asked[0] == "p00" and any(a.startswith("p00.q") for a in asked)
    kinds = [r["item_kind"] for r in product.rows]
    assert kinds.count("voiceprint") == 2 and kinds.count("probe") == len(kinds) - 2
    shared = [r for r in product.rows if r["participant_id"] == "ami:A"]
    assert {r["n_members"] for r in shared} == {2}
    digest = store.sha256_file(tmp_path / "items" / "room_A+B" / "R1.items.json")
    assert {r["items_sha256"] for r in product.rows} == {digest}
    assert product.tensors["vectors"].shape == (len(product.rows), 256)
    assert product.tensors["quality"].shape == (len(product.rows),)


def test_a_reply_from_another_model_stores_nothing(tmp_path: Path) -> None:
    with pytest.raises(BankError, match="nothing is stored"):
        _producer(tmp_path, _Engine("pyannote/speaker-diarization-community-1@other")).produce(
            _recording(), [], ["speaker"]
        )


def test_a_recording_without_a_plan_is_refused(tmp_path: Path) -> None:
    producer = _producer(tmp_path, _Engine())
    gone = Recording("ami", "R9", "test", Path("x.wav"), "f" * 64, 100.0, Path("x.rttm"))
    with pytest.raises(BankError, match="timeline.py items"):
        producer.produce(gone, [], ["speaker"])


def test_the_exported_key_is_what_the_scorer_reads(tmp_path: Path) -> None:
    producer = _producer(tmp_path, _Engine())
    layout = producer.layout
    store.publish(
        layout, layout.labels("ami", "R1"), store.dump_jsonl([{"participant_id": "ami:A"}])
    )
    report = exporter.export_producer(
        layout, tmp_path / "bank.sha256", producer, [_recording()], log=lambda _: None
    )
    assert len(report.written) == 2
    key_id = producer.key_document("speaker")["key_id"]
    loaded = load_vendor_key(layout, key_id, [_recording()])
    assert {v.kind for v in loaded} == {"voiceprint", "probe"}
    assert {v.participant for v in loaded} == {"ami:A", "ami:C"}
    assert (
        json.loads(layout.key_json(key_id).read_text())["identity"]["segmentation"]["recipe"]
        == "room_A+B"
    )


def test_a_vendor_key_read_as_a_voiceprint_path_holds_only_the_voiceprint_items(
    tmp_path: Path,
) -> None:
    """``space.py`` compares voiceprints: a probe item (one 2-10 s window) is not one.

    A probe can carry as much speech as a short voiceprint item, so the per-participant choice in
    ``space.py`` (most speech wins) could pick it if it were loaded.
    """
    producer = _producer(tmp_path, _Engine())
    layout = producer.layout
    store.publish(
        layout, layout.labels("ami", "R1"), store.dump_jsonl([{"participant_id": "ami:A"}])
    )
    exporter.export_producer(
        layout, tmp_path / "bank.sha256", producer, [_recording()], log=lambda _: None
    )
    key_id = producer.key_document("speaker")["key_id"]
    path = load_path(layout, key_id, [_recording()])
    assert sorted(s.label for s in path.speakers) == ["p00", "p01"]
    assert sorted(s.participant for s in path.speakers) == ["ami:A", "ami:C"]
