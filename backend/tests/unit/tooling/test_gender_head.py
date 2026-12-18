"""The voiceprint gender head (SX-1): splits, metrics, the head file, the bank guard, the rows."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from gender_head import audio_model
from gender_head import data
from gender_head import evaluate
from gender_head import metrics
from gender_head import model
from gender_head import pipeline
from gender_head import splits
from gender_head import train
from speaker_bank import attributes
from speaker_bank import keys
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError

FP = model.Fingerprint("wespeaker-test", "rev0")


# -- splits -------------------------------------------------------------------------------------


def test_a_participant_in_train_and_test_meetings_is_evaluation_only():
    split = splits.build_split(
        [("a", "train"), ("b", "train"), ("b", "test"), ("c", "dev"), ("c", "test"), ("d", "dev")]
    )
    assert split.sides == {"a": "train", "b": "test", "c": "test", "d": "dev"}
    assert split.multi_split == ("b", "c")
    # b's train-meeting pair and c's dev-meeting pair are dropped, never trained on
    assert split.side_of_pair("b", "train") is None
    assert split.side_of_pair("b", "test") == "test"
    assert split.dropped_pairs == 2


def test_a_participant_only_in_an_unassigned_meeting_is_listed_not_assigned():
    split = splits.build_split([("a", "train"), ("z", "unassigned")])
    assert split.unassigned == ("z",)
    assert "z" not in split.sides


def test_a_split_by_turn_is_caught_before_fitting():
    # red: splitting turns instead of participants puts one voice on both sides
    leaky = [("a", "train"), ("a", "test"), ("b", "train")]
    with pytest.raises(splits.SplitError, match="a"):
        splits.check_disjoint(leaky)
    splits.check_disjoint([("a", "train"), ("b", "test")])


# -- metrics ------------------------------------------------------------------------------------


def test_ece_of_a_calibrated_set_is_zero_and_of_an_overconfident_one_is_positive():
    conf = np.full(100, 0.8)
    calibrated = np.arange(100) % 5 != 0  # 80 right, spread over every bin
    assert metrics.ece(conf, calibrated) == pytest.approx(0.0, abs=1e-12)
    overconfident = np.arange(100) % 2 == 0
    assert metrics.ece(conf, overconfident) == pytest.approx(0.3)


def test_ece_uses_equal_mass_bins_and_rejects_an_empty_set():
    conf = np.concatenate([np.full(50, 0.55), np.full(50, 0.95)])
    right = np.concatenate([np.array([True] * 25 + [False] * 25), np.ones(50, dtype=bool)])
    assert metrics.ece(conf, right, bins=2) == pytest.approx(0.5 * 0.05 + 0.5 * 0.05)
    with pytest.raises(ValueError):
        metrics.ece(np.array([]), np.array([]))


def test_bucket_accuracy_counts_each_bucket_once():
    rows = metrics.accuracy_by_bucket(
        np.array([1.0, 1.5, 3.0, 7.0, 12.0, 30.0]), np.array([1, 0, 1, 1, 0, 0], dtype=bool)
    )
    assert [r["n"] for r in rows] == [2, 1, 1, 2]
    assert [r["accuracy"] for r in rows] == [0.5, 1.0, 1.0, 0.0]


def test_an_abstention_is_a_missed_recall_not_a_hit():
    recall = metrics.recall_by_class(["M", "M", "F"], ["M", None, "F"])
    assert recall == {"M": 0.5, "F": 1.0}


# -- the head -----------------------------------------------------------------------------------


def _placeholder_vectors() -> tuple[np.ndarray, np.ndarray]:
    """Six integer-pattern vectors (four entries of +-0.5, exactly unit norm), three per class."""
    x = np.zeros((6, model.DIM))
    for i in range(6):
        x[i, [0, 1, 2 + i, 20 + i]] = [0.5, 0.5 if i < 3 else -0.5, 0.5, -0.5]
    return x, np.array([True, True, True, False, False, False])


def test_a_head_round_trips_through_safetensors_bit_equal(tmp_path):
    x, male = _placeholder_vectors()
    weights = np.ones(6)
    w, b = model.fit_linear(x, male, weights, 1.0)
    a, c = model.fit_platt(x @ w + b, male, weights)
    head = model.GenderHead.from_fit(w, b, a, c, FP, abstain_below_s=2.5)
    path = tmp_path / "head.safetensors"
    model.save_head(head, path)
    back = model.load_head(path)
    for name in ("w", "b", "a", "c"):
        assert getattr(back, name).tobytes() == getattr(head, name).tobytes()
        assert getattr(back, name).dtype == np.float32
    assert back.fingerprint == FP
    assert back.abstain_below_s == 2.5
    np.testing.assert_array_equal(back.p_male(x, FP), head.p_male(x, FP))
    assert path.stat().st_size < 2048  # w[256] + three scalars in float32, plus the header


def test_the_head_labels_its_training_vectors_and_confidence_is_the_larger_side():
    x, male = _placeholder_vectors()
    w, b = model.fit_linear(x, male, np.ones(6), 10.0)
    a, c = model.fit_platt(x @ w + b, male, np.ones(6))
    head = model.GenderHead.from_fit(w, b, a, c, FP)
    labels = [head.classify(v, FP)[0] for v in x]
    assert labels == ["M", "M", "M", "F", "F", "F"]
    p = head.p_male(x, FP)
    assert all(head.classify(v, FP)[1] == max(pi, 1 - pi) for v, pi in zip(x, p, strict=True))


def test_the_head_refuses_a_vector_of_another_embedding_space():
    x, male = _placeholder_vectors()
    w, b = model.fit_linear(x, male, np.ones(6), 1.0)
    head = model.GenderHead.from_fit(w, b, 1.0, 0.0, FP)
    with pytest.raises(model.FingerprintError):
        head.p_male(x, model.Fingerprint("wespeaker-test", "rev1"))
    with pytest.raises(model.FingerprintError):
        head.classify(x[0], model.Fingerprint("another-model", "rev0"))


def test_the_head_refuses_vectors_that_are_not_256_d_unit_norm():
    head = model.GenderHead.from_fit(np.zeros(model.DIM), 0.0, 1.0, 0.0, FP)
    with pytest.raises(model.VectorError, match="256"):
        head.logit(np.ones((1, 128)) / np.sqrt(128))
    with pytest.raises(model.VectorError, match="normalised"):
        head.logit(np.ones((1, model.DIM)))


def test_the_head_abstains_below_the_speech_minimum_but_still_reports_confidence():
    x, male = _placeholder_vectors()
    w, b = model.fit_linear(x, male, np.ones(6), 10.0)
    head = model.GenderHead.from_fit(w, b, 1.0, 0.0, FP, abstain_below_s=5.0)
    assert head.classify(x[0], FP, speech_s=4.9)[0] is None
    assert head.classify(x[0], FP, speech_s=5.0)[0] == "M"


def test_platt_scaling_stays_finite_on_a_perfectly_separable_set():
    z = np.array([-3.0, -2.0, 2.0, 3.0])
    a, c = model.fit_platt(z, np.array([False, False, True, True]), np.ones(4))
    assert np.isfinite([a, c]).all()
    assert a > 0


def test_participant_weights_give_each_class_and_each_participant_the_same_total():
    pids = ["a", "a", "a", "a", "b", "c", "c"]
    male = np.array([True, True, True, True, False, False, False])
    w = model.participant_weights(pids, male)
    assert w.mean() == pytest.approx(1.0)
    by = {p: w[[i for i, q in enumerate(pids) if q == p]].sum() for p in "abc"}
    assert by["a"] == pytest.approx(by["b"] + by["c"])  # one male participant, two female
    assert by["b"] == pytest.approx(by["c"])


# -- the bank guard -----------------------------------------------------------------------------


def _rows_for(key_doc, recording, participants, kind, vectors_by_participant):
    rows = []
    for i, label in enumerate(participants):
        n = len(vectors_by_participant[label])
        rows.append(
            {
                "row": i,
                "kind": kind,
                "key_id": key_doc["key_id"],
                "dataset": recording.dataset,
                "split": recording.split,
                "recording_id": recording.recording_id,
                "recording_sha256": "f" * 64,
                "participant_id": f"{recording.dataset}:{label}",
                "ref_speaker": label,
                "speech_s": 3.0 * n,
                "turn_id": None,
            }
        )
    return rows


def _unit(rng, sign):
    v = rng.normal(size=model.DIM) * 0.15
    v[:8] += sign
    return v / np.linalg.norm(v)


def _key(kind):
    identity = {
        "producer": "reference",
        "kind": kind,
        "embedding_model": keys.model_ref("wespeaker-test", "repo", "rev0", {"w.bin": "a" * 64}),
        "segmentation": keys.reference_segmentation("ot-speaker-bank-labels/v1"),
        "policy": keys.make_policy(
            "turn" if kind == "turn" else "speaker_reference",
            normalisation="l2",
            math="fp32",
            execution="cpu",
        ),
    }
    return keys.key_document(identity, stages_available=["vectors"], provenance={})


MEETINGS = [
    ("ami", "T1", "train", ["FA1", "MA2", "FA3", "MA4", "MX5"]),
    ("ami", "T2", "train", ["FA1", "MA2", "FA3", "MA4"]),
    ("ami", "D1", "dev", ["FD1", "MD2", "FD3", "MD4"]),
    ("ami", "E1", "test", ["FE1", "ME2", "FE3", "MX5"]),
    ("icsi", "B1", "-", ["fi1", "mi2", "fi3", "mi4"]),
]


def _recording(dataset, rid, split):
    return Recording(dataset, rid, split, Path("/none.wav"), "f" * 64, 1.0, Path("/none.rttm"))


@pytest.fixture
def tiny_bank(tmp_path, monkeypatch):
    """A pinned bank with reference turn and speaker vectors for five small meetings."""
    layout = store.Layout(tmp_path / "bank")
    docs = {"turn": _key("turn"), "speaker": _key("speaker")}
    for doc in docs.values():
        store.publish(layout, layout.key_json(doc["key_id"]), store.dump_json(doc))
    rng = np.random.default_rng(7)
    recordings: dict[str, list[Recording]] = {"ami": [], "icsi": []}
    for dataset, rid, split, people in MEETINGS:
        rec = _recording(dataset, rid, split)
        recordings[dataset].append(rec)
        turns = {p: [_unit(rng, 1.0 if p[0] in "mM" else -1.0) for _ in range(4)] for p in people}
        for kind, doc in docs.items():
            vecs = {
                p: (turns[p] if kind == "turn" else [np.mean(turns[p], axis=0)]) for p in people
            }
            if kind == "turn":
                order = [p for p in people for _ in range(4)]
                x = np.vstack([v for p in people for v in vecs[p]]).astype(np.float32)
                rows = [
                    {
                        **_rows_for(doc, rec, [p], kind, {p: [0]})[0],
                        "row": i,
                        "speech_s": 3.0,
                    }
                    for i, p in enumerate(order)
                ]
            else:
                x = np.vstack([vecs[p][0] / np.linalg.norm(vecs[p][0]) for p in people]).astype(
                    np.float32
                )
                rows = _rows_for(doc, rec, people, kind, {p: [0, 0, 0, 0] for p in people})
            store.publish(
                layout,
                layout.recording_file(doc["key_id"], dataset, rid, "safetensors"),
                store.tensors_bytes({"vectors": x}, store.rows_schema_header(doc["key_id"])),
            )
            store.publish(
                layout,
                layout.recording_file(doc["key_id"], dataset, rid, "rows.jsonl"),
                store.dump_jsonl(rows),
            )
    for dataset in ("ami", "icsi"):
        labels = sorted({p for d, _, _, ps in MEETINGS if d == dataset for p in ps})
        lookup = {p: ("M" if p[0] in "mM" else "F") for p in labels}
        attributes.write(layout, dataset, attributes.build_rows(dataset, labels, lookup, "c" * 64))
    paths = data.BankPaths(layout, tmp_path / "bank.sha256", tmp_path / "keys.json")
    store.append_manifest(layout, paths.manifest, paths.keys)
    monkeypatch.setattr(pipeline, "_recordings", lambda dataset: recordings[dataset])
    return paths, docs, recordings


def _load(paths, docs):
    return pipeline.load_corpus(paths, docs["turn"]["key_id"], docs["speaker"]["key_id"])


def test_the_corpus_keeps_every_voice_on_one_side(tiny_bank):
    paths, docs, _ = tiny_bank
    corpus = _load(paths, docs)
    assert corpus.split.multi_split == ("ami:MX5",)
    train_ids = set(corpus.turns.on_side("train").participant)
    eval_ids = set(corpus.turns.on_side("dev", "test", "cross").participant)
    assert not train_ids & eval_ids
    assert "ami:MX5" not in train_ids
    assert "ami:MX5" in set(corpus.turns.on_side("test").participant)
    assert corpus.fingerprint == FP
    summary = pipeline.split_summary(corpus)
    assert summary["train"]["participants_M"] == 2 and summary["train"]["participants_F"] == 2
    assert summary["cross"]["speaker_pairs"] == 4


def test_split_head_trains_on_train_calibrates_on_dev_and_scores_the_held_out_sides(tiny_bank):
    paths, docs, _ = tiny_bank
    corpus = _load(paths, docs)
    head, report = train.fit_split_head(
        corpus.turns.on_side("train"), corpus.turns.on_side("dev"), corpus.fingerprint
    )
    assert report["train_participants"] == 4 and report["dev_participants"] == 4
    results = evaluate.score_pairs(head, corpus.speakers.on_side("test"), corpus.fingerprint)
    assert len(results) == 4
    assert sum(r.label == r.sex for r in results) == 4
    agg = evaluate.head_only_metrics("ami_test", results)
    assert agg["ami_test.head_errors"]["value"] == 0
    assert agg["ami_test.head_recall_M"]["n"] == 2


def test_the_trainer_refuses_a_bank_that_does_not_verify(tiny_bank):
    paths, docs, _ = tiny_bank
    victim = paths.layout.recording_file(docs["turn"]["key_id"], "ami", "T1", "safetensors")
    victim.write_bytes(victim.read_bytes()[:-1] + b"\x00")
    with pytest.raises(BankError, match="MISMATCH"):
        _load(paths, docs)


def test_a_file_that_is_not_pinned_is_never_read(tiny_bank):
    # red: reading without the pin check would load the stray file
    paths, docs, _ = tiny_bank
    stray = paths.layout.recording_file(docs["turn"]["key_id"], "ami", "ZZ", "safetensors")
    store.publish(paths.layout, stray, b"not a bank file")
    with pytest.raises(BankError, match="not pinned"):
        data.read_pinned(paths, stray)
    with pytest.raises(BankError, match="NOT PINNED"):
        _load(paths, docs)


def test_a_recording_without_vectors_is_a_pending_leg_naming_the_command(tiny_bank, monkeypatch):
    paths, docs, recordings = tiny_bank
    monkeypatch.setattr(
        pipeline,
        "_recordings",
        lambda dataset: [*recordings[dataset], _recording(dataset, "NOPE", "train")],
    )
    with pytest.raises(pipeline.PendingLegError, match=r"run-bank\.sh --gpu 1 --set ami"):
        _load(paths, docs)


def test_the_study_package_never_uses_pickle():
    banned = ("import pickle", "from pickle", "allow_pickle=True", "cPickle", "torch.load(")
    files = sorted((_SCRIPTS / "gender_head").glob("*.py"))
    assert len(files) >= 8
    hits = [p.name for p in files if any(b in p.read_text(encoding="utf-8") for b in banned)]
    assert hits == []


# -- the rows -----------------------------------------------------------------------------------


def _result(sex, p_male, recording="R", speaker="S", speech_s=30.0):
    label = "M" if p_male >= 0.5 else "F"
    return evaluate.PairResult(recording, speaker, f"ami:{speaker}", sex, label, p_male, speech_s)


def _audio(label, confidence, sex, recording="R", speaker="S", clips=()):
    return (recording, speaker), audio_model.AudioSpeaker(label, confidence, sex, list(clips))


def test_g1_counts_head_errors_against_audio_errors_on_the_common_pairs_only():
    results = [
        _result("M", 0.9, speaker="a"),
        _result("F", 0.8, speaker="b"),  # head wrong
        _result("F", 0.1, speaker="c"),
        _result("M", 0.2, speaker="d"),  # head wrong, no audio result
    ]
    audio = dict(
        [
            _audio("M", 0.9, "M", speaker="a"),
            _audio("M", 0.7, "F", speaker="b"),  # audio wrong too
            _audio("M", 0.9, "F", speaker="c"),  # audio wrong, head right
        ]
    )
    agg = evaluate.audio_comparison("ami_test", results, audio)
    assert agg["ami_test.common_pairs"]["value"] == 3
    assert agg["ami_test.head_errors_common"]["value"] == 1
    assert agg["ami_test.audio_errors"]["value"] == 2
    assert agg["ami_test.errors_minus_audio"]["value"] == -1


def test_g3_recall_gap_is_the_worst_class_where_the_audio_model_is_better():
    results = [_result("F", 0.9, speaker="a"), _result("F", 0.1, speaker="b")]
    audio = dict([_audio("F", 0.9, "F", speaker="a"), _audio("F", 0.9, "F", speaker="b")])
    agg = evaluate.audio_comparison("icsi", results, audio)
    assert agg["icsi.recall_gap_worst"]["value"] == pytest.approx(0.5)  # F recall 1.0 against 0.5


def test_g4_pooled_ece_is_reported_for_both_models_and_their_difference():
    results = [_result("M", 0.99, speaker=f"s{i}") for i in range(10)]
    audio = dict(_audio("M", 0.6, "M", speaker=f"s{i}") for i in range(10))
    agg = evaluate.pooled_calibration(results, audio)
    assert agg["pooled.head_ece"]["value"] == pytest.approx(0.01)
    assert agg["pooled.audio_ece"]["value"] == pytest.approx(0.4)
    assert agg["pooled.ece_minus_audio"]["value"] == pytest.approx(0.01 - 0.4)


def test_without_audio_results_the_audio_rows_are_absent_not_zero():
    results = [_result("M", 0.9)]
    assert evaluate.audio_comparison("ami_test", results, {}) == {}
    assert "pooled.audio_ece" not in evaluate.pooled_calibration(results, None)


def test_the_audio_outputs_file_is_read_without_the_model(tmp_path):
    doc = {
        "speakers": [
            {
                "recording": "R",
                "speaker": "S",
                "sex": "female",
                "label": "female",
                "confidence": 0.9,
                "clips": [{"start": 0.0, "end": 4.0, "probs": {"male": 0.2, "female": 0.8}}],
            }
        ]
    }
    path = tmp_path / "outputs.json"
    path.write_text(json.dumps(doc))
    out = audio_model.load_outputs(path)
    assert out[("R", "S")].label == "F"
    assert out[("R", "S")].clips == [(4.0, True)]


def test_g5_counts_only_speakers_v070_got_right_that_the_head_labels_differently():
    x, male = _placeholder_vectors()
    head = model.GenderHead.from_fit(
        model.fit_linear(x, male, np.ones(6), 10.0)[0], 0.0, 1.0, 0.0, FP
    )
    lab = train.Labelled(
        x[[0, 3, 5]],
        ["ami:p1", "ami:p2", "ami:p3"],
        np.array(["M", "F", "M"]),
        ["cross"] * 3,
        np.array([60.0, 50.0, 6.0]),
        [
            {"recording_id": "R", "sys_speaker": "SPEAKER_00", "map_purity": 0.9},
            {"recording_id": "R", "sys_speaker": "SPEAKER_01", "map_purity": 0.9},
            {"recording_id": "R", "sys_speaker": "SPEAKER_02", "map_purity": 0.4},
        ],
    )
    v070 = {("R", "SPEAKER_00"): "M", ("R", "SPEAKER_01"): "M", ("R", "SPEAKER_02"): "M"}
    agg, rows = evaluate.baseline3(head, lab, v070, FP)
    assert agg["g5.v070_correct"]["value"] == 2  # speakers 00 and 02
    assert agg["g5.disagreements_on_v070_correct"]["value"] == 1  # speaker 02: head says F
    assert rows[1]["v070_correct"] is False and rows[1]["differs"] is True  # listed, not counted
    assert rows[2]["speech_s"] == 6.0 and rows[2]["purity"] == 0.4
