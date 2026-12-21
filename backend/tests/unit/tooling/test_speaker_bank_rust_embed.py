"""The ``rust-embed`` producer: windows from the app's rule, vectors from a stand-in ``Embed``."""

from __future__ import annotations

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


def _recording():
    return Recording("ami", "R1", "test", Path("x.wav"), "f" * 64, 100.0, Path("x.rttm"))


def _labels():
    def turn(pid, spans):
        return {
            "participant_id": pid,
            "ref_speaker": pid.split(":")[1],
            "clean_spans": spans,
            "start_s": spans[0][0],
            "end_s": spans[-1][1],
        }

    return [
        turn("ami:P0", [[0.0, 20.0], [40.0, 41.0]]),
        turn("ami:P1", [[20.0, 40.0]]),
        turn("ami:P2", [[41.0, 41.2]]),  # shorter than 0.5 s: no usable window
    ]


def _unit(seed):
    vec = np.random.default_rng(seed).normal(size=256)
    return tuple(float(x) for x in vec / np.linalg.norm(vec))


class _Engine:
    """Stands in for ``embed_items``; records the call and answers a fixed vector per ref."""

    def __init__(self, revision=_REVISION, skip=(), math="fp32"):
        self.calls = []
        self.revision = revision
        self.math = math
        self.skip = set(skip)
        self.vectors = {}

    def __call__(self, bucket, key, items):
        self.calls.append((bucket, key, [(i.ref, list(i.windows)) for i in items]))
        out = []
        for n, item in enumerate(items):
            self.vectors[item.ref] = _unit(n)
            skipped = item.ref in self.skip
            out.append(
                _Result(
                    item.ref,
                    "insufficient_speech" if skipped else "ok",
                    None if skipped else self.vectors[item.ref],
                    0.9,
                    len(item.windows),
                )
            )
        return out, _Fingerprint(self.revision, self.math)


@pytest.fixture
def models(tmp_path):
    path = tmp_path / "models"
    path.mkdir()
    (path / "wespeaker-multimask-tail.safetensors").write_bytes(b"placeholder weights")
    return path


def _producer(
    tmp_path,
    models,
    engine,
    segmentation="reference-rttm",
    *,
    device="cpu",
    math="fp32",
    probe="cpu",
):
    return RustEmbedProducer(
        store.Layout(tmp_path / "bank"),
        segmentation=segmentation,
        models_dir=models,
        model_revision=_REVISION,
        bucket="media",
        device=device,
        math=math,
        embed=engine,
        device_probe=lambda: probe,
    )


def test_the_segmentation_is_part_of_the_key(tmp_path, models):
    engine = _Engine()
    ref = _producer(tmp_path, models, engine).key_document("speaker")
    sys_a = _producer(tmp_path, models, engine, "system:" + "a" * 16).key_document("speaker")
    sys_b = _producer(tmp_path, models, engine, "system:" + "b" * 16).key_document("speaker")
    assert len({ref["key_id"], sys_a["key_id"], sys_b["key_id"]}) == 3
    assert keys.validate_key_document(sys_a)["identity"]["producer"] == "rust-embed"
    assert sys_a["identity"]["policy"]["select"] == "top5_longest_merged"


def test_the_engine_device_and_math_are_part_of_the_key(tmp_path, models):
    """Lite (CPU) and GPU vectors over one segmentation are two keys, never one (lite parity)."""
    engine = _Engine()
    seg = "system:" + "a" * 16
    cpu = _producer(tmp_path, models, engine, seg).key_document("speaker")
    cuda = _producer(tmp_path, models, engine, seg, device="cuda", math="tf32").key_document(
        "speaker"
    )
    cuda32 = _producer(tmp_path, models, engine, seg, device="cuda").key_document("speaker")
    assert len({cpu["key_id"], cuda["key_id"], cuda32["key_id"]}) == 3
    assert (cpu["identity"]["policy"]["execution"], cpu["identity"]["policy"]["math"]) == (
        "cpu",
        "fp32",
    )
    assert (cuda["identity"]["policy"]["execution"], cuda["identity"]["policy"]["math"]) == (
        "cuda",
        "tf32",
    )


def test_a_reply_in_other_math_stores_nothing(tmp_path, models):
    engine = _Engine(math="tf32")
    with pytest.raises(BankError, match="nothing is stored"):
        _producer(tmp_path, models, engine).produce(_recording(), _labels(), ["speaker"])


def test_an_engine_on_another_device_is_refused_before_any_call(tmp_path, models):
    engine = _Engine()
    with pytest.raises(BankError, match="embeds on 'cuda'"):
        _producer(tmp_path, models, engine, probe="cuda").produce(
            _recording(), _labels(), ["speaker"]
        )
    assert engine.calls == []


def test_an_unknown_device_or_math_is_refused(tmp_path, models):
    with pytest.raises(BankError, match="device must be one of"):
        _producer(tmp_path, models, _Engine(), device="gpu")
    with pytest.raises(BankError, match="device must be one of"):
        _producer(tmp_path, models, _Engine(), math="fp16")


def test_windows_follow_the_apps_rule_and_every_vector_is_the_engines(tmp_path, models):
    engine = _Engine()
    product = _producer(tmp_path, models, engine).produce(_recording(), _labels(), ["speaker"])[
        "speaker"
    ]
    (bucket, key, items) = engine.calls[0]
    assert (bucket, key) == ("media", "speaker-bank/ami/R1.wav")
    by_ref = dict(items)
    assert set(by_ref) == {"ami:P0", "ami:P1"}  # P2's 0.2 s span is below the 0.5 s floor
    assert all(0 < len(w) <= 5 and all(b - a >= 0.5 for a, b in w) for w in by_ref.values())
    assert [r["participant_id"] for r in product.rows] == ["ami:P0", "ami:P1"]
    np.testing.assert_allclose(product.tensors["vectors"][1], engine.vectors["ami:P1"], atol=1e-7)
    assert product.tensors["windows_used"].tolist() == [len(by_ref[p]) for p in by_ref]


def test_an_item_without_enough_speech_gets_no_vector(tmp_path, models):
    engine = _Engine(skip={"ami:P0"})
    product = _producer(tmp_path, models, engine).produce(_recording(), _labels(), ["speaker"])[
        "speaker"
    ]
    assert [r["participant_id"] for r in product.rows] == ["ami:P1"]
    assert product.tensors["vectors"].shape == (1, 256)


def test_a_reply_from_another_model_stores_nothing(tmp_path, models):
    engine = _Engine(revision="pyannote/speaker-diarization-community-1@other")
    with pytest.raises(BankError, match="nothing is stored"):
        _producer(tmp_path, models, engine).produce(_recording(), _labels(), ["speaker"])


def test_system_segmentation_exports_a_key_the_comparison_reads(tmp_path, models):
    layout = store.Layout(tmp_path / "bank")
    chunk_key = "c" * 16
    rttm = layout.recording_file(chunk_key, "ami", "R1", "rttm")
    rttm.parent.mkdir(parents=True)
    rttm.write_text(
        "SPEAKER R1 1 0.000 20.000 <NA> <NA> SPEAKER_00 <NA> <NA>\n"
        "SPEAKER R1 1 20.000 20.000 <NA> <NA> SPEAKER_01 <NA> <NA>\n"
    )
    label_rows = [
        {"participant_id": "ami:P0", "ref_speaker": "P0", "start_s": 0.0, "end_s": 20.0},
        {"participant_id": "ami:P1", "ref_speaker": "P1", "start_s": 20.0, "end_s": 40.0},
    ]
    store.publish(layout, layout.labels("ami", "R1"), store.dump_jsonl(label_rows))
    producer = _producer(tmp_path, models, _Engine(), f"system:{chunk_key}")
    report = exporter.export_producer(
        layout, tmp_path / "bank.sha256", producer, [_recording()], log=lambda _: None
    )
    assert len(report.written) == 2
    key_id = producer.key_document("speaker")["key_id"]
    path = load_path(layout, key_id, [_recording()])
    assert sorted(s.participant for s in path.speakers) == ["ami:P0", "ami:P1"]
    assert sorted(s.label for s in path.speakers) == ["SPEAKER_00", "SPEAKER_01"]
