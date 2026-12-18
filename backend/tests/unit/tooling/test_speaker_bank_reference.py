"""The reference producer's speaker pooling, on the real turn rows of the format fixture."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import labels
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.producers.reference import ReferenceProducer

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "speaker_bank"


@pytest.fixture(scope="module")
def turn_file():
    tensors, _ = store.read_tensors(_FIXTURES / "py_written.safetensors")
    rows = store.parse_jsonl((_FIXTURES / "py_written.rows.jsonl").read_bytes())
    rec = Recording(
        "ami", "ES2004a", "test", Path("x.wav"), "f" * 64, 1049.0, _FIXTURES / "ES2004a.head.rttm"
    )
    return tensors, rows, labels.build_labels(rec, rec.reference_rttm.read_text())


def test_one_speaker_vector_per_participant_weighted_by_clean_speech(turn_file):
    tensors, rows, reference = turn_file
    product = ReferenceProducer._speaker_product(tensors, rows, reference)
    participants = sorted({r["participant_id"] for r in rows})
    assert [r["participant_id"] for r in product.rows] == participants
    for out_row in product.rows:
        members = [r for r in rows if r["participant_id"] == out_row["participant_id"]]
        weights = np.asarray([m["speech_s"] for m in members])
        mean = (tensors["vectors"][[m["row"] for m in members]] * weights[:, None]).sum(axis=0)
        expected = mean / np.linalg.norm(mean)
        got = product.tensors["vectors"][out_row["row"]]
        assert got == pytest.approx(expected.astype(np.float32), rel=1e-5)
        assert out_row["speech_s"] == pytest.approx(weights.sum(), abs=1e-3)
    assert np.linalg.norm(product.tensors["vectors"], axis=1) == pytest.approx(1.0, abs=1e-5)


def test_speaker_rows_validate_against_their_tensor(turn_file):
    from speaker_bank import keys

    tensors, rows, reference = turn_file
    product = ReferenceProducer._speaker_product(tensors, rows, reference)
    doc = keys.key_document(
        {
            "producer": "reference",
            "kind": "speaker",
            "embedding_model": keys.model_ref("m", "r", "v", {"w": "a" * 64}),
            "segmentation": keys.reference_segmentation("ot-speaker-bank-labels/v1"),
            "policy": keys.make_policy(
                "speaker_reference", normalisation="l2", math="fp32", execution="cpu"
            ),
        },
        stages_available=["vectors"],
        provenance={},
    )
    full = [
        {
            **r,
            "kind": "speaker",
            "key_id": doc["key_id"],
            "dataset": "ami",
            "split": "test",
            "recording_id": "ES2004a",
            "recording_sha256": "f" * 64,
        }
        for r in product.rows
    ]
    store.validate_rows(full, product.tensors, doc)
    full[-1] = {**full[-1], "row": len(full)}
    with pytest.raises(BankError, match="outside tensor"):
        store.validate_rows(full, product.tensors, doc)
