"""Voiceprint space study (SX-3): poolings, the space refusals, pairing, separation, decisions.

Every vector is a placeholder (seeded random unit vectors or hand-built tensors); nothing here
reads the real bank.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import keys
from speaker_bank import pooling
from speaker_bank import space
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.paths import check_same_space
from speaker_bank.paths import load_path

_DIM = 256
_REPO = "pyannote/speaker-diarization-community-1"


def _unit(rng, n=1):
    raw = rng.normal(size=(n, _DIM))
    return (raw / np.linalg.norm(raw, axis=1, keepdims=True)).astype(np.float32)


def _recording(rid):
    return Recording("ami", rid, "test", Path("x.wav"), "f" * 64, 100.0, Path("x.rttm"))


def _identity(producer, kind, *, repository=f"{_REPO}/embedding", revision="r1", seg="s"):
    return {
        "producer": producer,
        "kind": kind,
        "embedding_model": keys.model_ref("wespeaker", repository, revision, {"w.bin": "a" * 64}),
        "segmentation": {"kind": "model", "name": seg, "revision": "r1"},
        "policy": keys.make_policy(
            "speaker_system" if kind == "speaker" else "chunk",
            normalisation="l2" if kind == "speaker" else "none",
            math="fp32",
            execution="cpu",
        ),
    }


class FakeBank:
    """A tiny bank under tmp_path: key documents, safetensors, rows, rttm and labels."""

    def __init__(self, root: Path):
        self.layout = store.Layout(root)

    def _put(self, doc, rid, tensors, rows, rttm=None):
        store.publish(self.layout, self.layout.key_json(doc["key_id"]), store.dump_json(doc))
        meta = store.rows_schema_header(doc["key_id"])
        full = [
            {
                "kind": doc["identity"]["kind"],
                "key_id": doc["key_id"],
                "dataset": "ami",
                "split": "test",
                "recording_id": rid,
                "recording_sha256": "f" * 64,
                **row,
            }
            for row in rows
        ]
        base = self.layout.recording_file(doc["key_id"], "ami", rid, "safetensors")
        store.publish(self.layout, base, store.tensors_bytes(tensors, meta))
        rows_path = self.layout.recording_file(doc["key_id"], "ami", rid, "rows.jsonl")
        store.publish(self.layout, rows_path, store.dump_jsonl(full))
        if rttm is not None:
            path = self.layout.recording_file(doc["key_id"], "ami", rid, "rttm")
            store.publish(self.layout, path, rttm.encode())

    def speaker_key(self, identity, per_recording):
        """``per_recording = {rid: [(label, participant, speech_s, purity, vector), ...]}``."""
        doc = keys.key_document(identity, stages_available=["vectors"], provenance={})
        for rid, speakers in per_recording.items():
            vectors = np.stack([s[4] for s in speakers]).astype(np.float32)
            rows = [
                {
                    "row": i,
                    "sys_speaker": s[0],
                    "participant_id": s[1],
                    "speech_s": s[2],
                    "map_purity": s[3],
                    "map_overlap_s": s[2] * s[3],
                }
                for i, s in enumerate(speakers)
            ]
            self._put(doc, rid, {"vectors": vectors}, rows)
        return doc["key_id"]

    def chunk_key(self, identity, rid, tensors, labels_rows, rttm):
        doc = keys.key_document(identity, stages_available=sorted(tensors), provenance={})
        n = tensors["centroids"].shape[0]
        rows = [{"row": i, "sys_speaker": f"SPEAKER_{i:02d}"} for i in range(n)]
        self._put(doc, rid, tensors, rows, rttm=rttm)
        labels_path = self.layout.labels("ami", rid)
        if not labels_path.is_file():
            store.publish(self.layout, labels_path, store.dump_jsonl(labels_rows))
        return doc["key_id"]


@pytest.fixture
def bank(tmp_path):
    return FakeBank(tmp_path / "bank")


def _people(rng, n=3):
    return {f"ami:P{i}": _unit(rng)[0] for i in range(n)}


# -- poolings ---------------------------------------------------------------------------------


def test_p_b_is_the_unweighted_mean_of_assigned_finite_slots():
    emb = np.zeros((3, 2, 4), dtype=np.float32)
    emb[0, 0] = [1, 0, 0, 0]
    emb[1, 0] = [3, 0, 0, 0]
    emb[0, 1] = [0, 2, 0, 0]
    emb[1, 1] = [0, 9, 0, 0]  # unassigned (-2): must not pull cluster 1 towards [0, 11/3, ...]
    emb[2, 0] = [np.nan, 0, 0, 0]  # non-finite: skipped, as speakrs skips it
    emb[2, 1] = [0, 0, 5, 0]
    clusters = np.array([[0, 1], [0, -2], [0, 1]], dtype=np.int32)
    pooled = pooling.pool_slots(emb, clusters)
    assert pooled.counts.tolist() == [2, 2]
    np.testing.assert_allclose(pooled.vectors[0], [1, 0, 0, 0])
    expected = np.array([0, 2, 5, 0]) / np.linalg.norm([0, 2, 5, 0])
    np.testing.assert_allclose(pooled.vectors[1], expected, atol=1e-6)
    assert pooled.valid.tolist() == [True, True]


def test_a_cluster_with_no_usable_slot_is_invalid_not_zero_divided():
    emb = np.ones((1, 2, 4), dtype=np.float32)
    clusters = np.array([[0, -2]], dtype=np.int32)
    pooled = pooling.pool_slots(emb, clusters, num_clusters=2)
    assert pooled.valid.tolist() == [True, False]
    assert not np.isnan(pooled.vectors).any()


def test_p_a_is_the_gamma_weighted_mean_of_the_kept_train_rows():
    emb = np.zeros((2, 2, 3), dtype=np.float32)
    emb[0, 0] = [1, 0, 0]
    emb[0, 1] = [0, 1, 0]
    emb[1, 0] = [3, 0, 0]
    chunk_idx = np.array([0, 0, 1])
    speaker_idx = np.array([0, 1, 0])
    gamma = np.array([[1.0, 0.0, 0.5], [0.0, 1.0, 0.0], [1.0, 0.0, 0.5]])
    pi = np.array([0.6, 0.4, 0.0])  # the third VBx speaker is below the keep threshold
    centroids = pooling.vbx_weighted(emb, chunk_idx, speaker_idx, gamma, pi)
    assert centroids.shape == (2, 3)
    np.testing.assert_allclose(centroids[0], [2.0, 0.0, 0.0])  # (1*1 + 3*1) / 2
    np.testing.assert_allclose(centroids[1], [0.0, 1.0, 0.0])


def test_the_clean_frame_floor_drops_slots_that_are_mostly_overlapped():
    # one chunk, 10 frames, two speakers: speaker 0 alone for 4 frames, both for 6.
    seg = np.zeros((1, 10, 2), dtype=np.uint8)
    seg[0, :, 0] = 1
    seg[0, 4:, 1] = 1
    clean = pooling.clean_frames(seg)
    assert clean.tolist() == [[4, 0]]
    weights = pooling.slot_weights("floor", seg)
    assert weights.tolist() == [[1.0, 0.0]]  # 4 >= 0.2 * 10; 0 < 2
    assert pooling.slot_weights("clean", seg).tolist() == [[4.0, 0.0]]


# -- the space refusals -----------------------------------------------------------------------


def test_a_128_d_key_is_refused_not_truncated(bank):
    rng = np.random.default_rng(1)
    bad = _unit(rng, 2)[:, :128]
    bad = bad / np.linalg.norm(bad, axis=1, keepdims=True)
    ident = _identity("v070-pyannote", "speaker")
    key = bank.speaker_key(
        ident, {"R1": [("S0", "ami:P0", 60.0, 0.9, bad[0]), ("S1", "ami:P1", 60.0, 0.9, bad[1])]}
    )
    with pytest.raises(BankError, match="256"):
        load_path(bank.layout, key, [_recording("R1")])


def test_a_non_unit_vector_is_refused(bank):
    rng = np.random.default_rng(2)
    ident = _identity("v070-pyannote", "speaker")
    key = bank.speaker_key(ident, {"R1": [("S0", "ami:P0", 60.0, 0.9, _unit(rng)[0] * 3.0)]})
    with pytest.raises(BankError, match="norm"):
        load_path(bank.layout, key, [_recording("R1")])


def test_a_foreign_fingerprint_is_refused_and_the_sidecar_export_is_accepted(bank):
    rng = np.random.default_rng(3)
    vec = _unit(rng)[0]
    rows = {"R1": [("S0", "ami:P0", 60.0, 0.9, vec)]}
    mine = bank.speaker_key(_identity("v070-pyannote", "speaker"), rows)
    foreign = bank.speaker_key(
        _identity("rust-speakrs", "speaker", repository="someone/else-embedding"), rows
    )
    other_rev = bank.speaker_key(_identity("rust-speakrs", "speaker", revision="r2"), rows)
    sidecar = bank.speaker_key(
        _identity("v070-native", "speaker", repository=_REPO, revision="sidecar-export"), rows
    )
    rec = [_recording("R1")]
    base = load_path(bank.layout, mine, rec)
    with pytest.raises(BankError, match="fingerprint"):
        check_same_space(base, load_path(bank.layout, foreign, rec))
    with pytest.raises(BankError, match="fingerprint"):
        check_same_space(base, load_path(bank.layout, other_rev, rec))
    note = check_same_space(base, load_path(bank.layout, sidecar, rec))
    assert "sidecar-export" in note


# -- compare, separation, decisions -----------------------------------------------------------


def _two_meetings(bank, rng, producer="v070-pyannote", *, people=None):
    people = people or _people(rng)
    ident = _identity(producer, "speaker", seg=producer)
    rows = {
        rid: [(f"S{i}", p, 90.0, 0.95, v) for i, (p, v) in enumerate(people.items())]
        for rid in ("R1", "R2")
    }
    return bank.speaker_key(ident, rows), people


def test_two_identical_keys_score_cosine_one_and_the_same_decisions(bank):
    rng = np.random.default_rng(4)
    key, _ = _two_meetings(bank, rng)
    recs = [_recording("R1"), _recording("R2")]
    a = load_path(bank.layout, key, recs)
    b = load_path(bank.layout, key, recs)
    scores = space.compare(a, b)
    assert scores["pair_min_cosine"]["value"] == pytest.approx(1.0, abs=1e-6)
    assert scores["pair_min_cosine"]["n"] == 6
    verdict = space.decisions([a, b], min_speech_s=30.0, min_purity=0.7)
    assert verdict["n_queries"]["value"] == 6
    assert verdict["decision_mismatches"]["value"] == 0
    assert verdict["max_abs_delta_cosine"]["value"] == pytest.approx(0.0, abs=1e-6)


def test_decisions_notice_a_path_that_swaps_two_people(bank):
    rng = np.random.default_rng(5)
    people = _people(rng)
    key, _ = _two_meetings(bank, rng, "v070-pyannote", people=people)
    names = list(people)
    swapped = dict(people)
    swapped[names[0]], swapped[names[1]] = people[names[1]], people[names[0]]
    other, _ = _two_meetings(bank, rng, "rust-speakrs", people=swapped)
    recs = [_recording("R1"), _recording("R2")]
    verdict = space.decisions(
        [load_path(bank.layout, key, recs), load_path(bank.layout, other, recs)],
        min_speech_s=30.0,
        min_purity=0.7,
    )
    assert verdict["decision_mismatches"]["value"] > 0


def test_separation_margin_is_smallest_same_minus_largest_different(bank):
    rng = np.random.default_rng(6)
    people = _people(rng, 2)
    names = list(people)
    noisy = {n: (v + 0.5 * _unit(rng)[0]) for n, v in people.items()}
    noisy = {n: v / np.linalg.norm(v) for n, v in noisy.items()}
    k1, _ = _two_meetings(bank, rng, "v070-pyannote", people=people)
    k2, _ = _two_meetings(bank, rng, "rust-speakrs", people=noisy)
    recs = [_recording("R1")]
    a, b = load_path(bank.layout, k1, recs), load_path(bank.layout, k2, recs)
    sep = space.separation(a, b, min_speech_s=30.0, min_purity=0.7)
    same = [float(people[n] @ noisy[n]) for n in names]
    diff = [float(people[names[0]] @ noisy[names[1]]), float(people[names[1]] @ noisy[names[0]])]
    assert sep["sep_same_min"]["value"] == pytest.approx(min(same), abs=1e-5)
    assert sep["sep_diff_max"]["value"] == pytest.approx(max(diff), abs=1e-5)
    assert sep["sep_margin"]["value"] == pytest.approx(min(same) - max(diff), abs=1e-5)
    assert sep["sep_margin"]["n"] == 4


def _constant(text: str, name: str) -> float:
    match = re.search(rf"^{name} = ([0-9.]+)", text, re.M)
    assert match is not None, name
    return float(match.group(1))


def test_the_bands_are_the_apps():
    constants = (
        _SCRIPTS.parents[1] / "backend" / "app" / "core" / "constants" / "speaker_matching.py"
    ).read_text()
    assert _constant(constants, "SPEAKER_CONFIDENCE_HIGH") == space.BAND_HIGH
    assert _constant(constants, "SPEAKER_CONFIDENCE_MEDIUM") == space.BAND_MEDIUM
    assert [space.band(c) for c in (0.8, 0.75, 0.6, 0.5, 0.49)] == [
        "HIGH",
        "HIGH",
        "MEDIUM",
        "MEDIUM",
        "LOW",
    ]


# -- a chunk key: P-A against P-B from the same tensors (row S-2) -----------------------------


def _chunk_fixture(rng):
    """Two speakers, six chunk slots: the stored centroid is the gamma-weighted P-A."""
    base = _unit(rng, 2)
    emb = np.zeros((4, 2, _DIM), dtype=np.float32)
    clusters = np.full((4, 2), -2, dtype=np.int32)
    for chunk in range(4):
        for slot in range(2):
            emb[chunk, slot] = base[slot] + 0.05 * rng.normal(size=_DIM)
            clusters[chunk, slot] = slot
    # one slot of speaker 0 is heavily contaminated by speaker 1: P-B includes it, P-A does not.
    emb[3, 0] = base[1]
    chunk_idx = np.array([0, 1, 2, 0, 1, 2, 3])
    speaker_idx = np.array([0, 0, 0, 1, 1, 1, 1])
    gamma = np.zeros((7, 2))
    gamma[:3, 0] = 1.0
    gamma[3:, 1] = 1.0
    pi = np.array([0.5, 0.5])
    centroids = pooling.vbx_weighted(emb, chunk_idx, speaker_idx, gamma, pi).astype(np.float32)
    return {
        "centroids": centroids,
        "embeddings": emb,
        "hard_clusters": clusters,
        "train_chunk_idx": chunk_idx,
        "train_speaker_idx": speaker_idx,
        "vbx_gamma": gamma,
        "vbx_pi": pi,
    }


def test_p_a_recomputed_from_the_tensors_equals_the_stored_centroid_and_p_b_differs(bank):
    rng = np.random.default_rng(7)
    tensors = _chunk_fixture(rng)
    labels = [
        {"start_s": 0.0, "end_s": 50.0, "participant_id": "ami:P0", "ref_speaker": "P0"},
        {"start_s": 50.0, "end_s": 100.0, "participant_id": "ami:P1", "ref_speaker": "P1"},
    ]
    rttm = (
        "SPEAKER R1 1 0.000 50.000 <NA> <NA> SPEAKER_00 <NA> <NA>\n"
        "SPEAKER R1 1 50.000 50.000 <NA> <NA> SPEAKER_01 <NA> <NA>\n"
    )
    key = bank.chunk_key(_identity("v070-pyannote", "chunk"), "R1", tensors, labels, rttm)
    rec = [_recording("R1")]
    stored = load_path(bank.layout, f"{key}:stored", rec)
    pa = load_path(bank.layout, f"{key}:pa", rec)
    pb = load_path(bank.layout, f"{key}:pb", rec)
    same = space.compare(stored, pa, min_speech_s=30.0)
    assert same["pair_min_cosine"]["value"] == pytest.approx(1.0, abs=1e-5)
    s2 = space.compare(pa, pb, min_speech_s=30.0)
    assert s2["pair_min_cosine"]["n"] == 2
    expected = []
    for spk in range(2):
        a = tensors["centroids"][spk] / np.linalg.norm(tensors["centroids"][spk])
        mean = tensors["embeddings"][:, spk][tensors["hard_clusters"][:, spk] == spk].mean(0)
        expected.append(float(a @ (mean / np.linalg.norm(mean))))
    assert s2["pair_min_cosine"]["value"] == pytest.approx(min(expected), abs=1e-5)
    assert min(expected) < 0.99  # the contaminated slot is visible


# -- the command: verify first ----------------------------------------------------------------


def _command_inputs(bank, tmp_path, rng):
    """Pin the two-meeting bank and write the sets file; return the shared argv prefix."""
    key, _ = _two_meetings(bank, rng)
    manifest = tmp_path / "bank.sha256"
    keys_json = tmp_path / "keys.json"
    store.append_manifest(bank.layout, manifest, keys_json)
    sets = tmp_path / "sets.json"
    sets.write_text(
        json.dumps(
            {
                "schema": "ot-speaker-bank-sets/v1",
                "sets": {"two": [{"dataset": "ami", "ids": ["R1", "R2"]}]},
            }
        )
    )
    prefix = [
        "--root",
        str(bank.layout.root),
        "--manifest",
        str(manifest),
        "--keys",
        str(keys_json),
        "--sets",
        str(sets),
    ]
    return key, prefix, tmp_path / "out"


def test_main_refuses_when_a_pinned_file_changed_and_scores_when_it_did_not(bank, tmp_path):
    key, prefix, out = _command_inputs(bank, tmp_path, np.random.default_rng(8))
    argv = [
        *prefix,
        "compare",
        "--set",
        "two",
        "--a",
        key,
        "--b",
        key,
        "--row",
        "S-3",
        "--out",
        str(out),
    ]
    catalog = {f"ami:{r}": _recording(r) for r in ("R1", "R2")}
    assert space.main(argv, catalog=catalog) == 0
    doc = json.loads(next(out.glob("*.score.json")).read_text())
    assert doc["schema"] == "ot-parity-score/v1"
    assert doc["aggregate"]["pair_min_cosine"]["value"] == pytest.approx(1.0, abs=1e-5)
    victim = bank.layout.recording_file(key, "ami", "R1", "rows.jsonl")
    victim.chmod(0o600)
    victim.write_bytes(victim.read_bytes() + b" ")
    assert space.main(argv, catalog=catalog) == 1


# -- clustering a path by the app's rule (G-8, corpus-scale cluster quality) -------------------


def test_cluster_quality_joins_one_person_across_meetings_and_scores_mapped_speakers(bank):
    """Three people in two meetings, plus a system speaker with no participant in R2.

    In R2 each person's vector is R1's plus noise, about 0.86 cosine (independent 256-d
    vectors are near-orthogonal, so different people stay near 0): complete linkage at 0.75
    joins each pair across meetings and every mapped speaker scores 1. The unmapped speaker is
    clustered (it can take part in a merge) but not scored, and is counted. At 0.95 nothing
    joins: recall falls to 1/2 and every participant is split, which a scorer that ignored the
    threshold would miss.
    """
    rng = np.random.default_rng(9)
    people = _people(rng)
    second = {p: v + 0.6 * _unit(rng)[0] for p, v in people.items()}
    second = {p: v / np.linalg.norm(v) for p, v in second.items()}
    assert all(0.8 < float(people[p] @ second[p]) < 0.95 for p in people)
    ident = _identity("rust-speakrs", "speaker", seg="rust-speakrs")
    rows = {
        rid: [(f"S{i}", p, 90.0, 0.95, v) for i, (p, v) in enumerate(voices.items())]
        for rid, voices in (("R1", people), ("R2", second))
    }
    rows["R2"].append(("S9", None, 5.0, 0.0, _unit(rng)[0]))
    key = bank.speaker_key(ident, rows)
    path = load_path(bank.layout, key, [_recording("R1"), _recording("R2")])

    got = space.cluster_quality(path, "complete", [0.75, 0.95])
    assert got["speakers_scored"]["value"] == 6
    assert got["speakers_unmapped"]["value"] == 1
    assert got["t0.75.bcubed_f1_speech"]["value"] == pytest.approx(1.0)
    assert got["t0.75.over_merged_clusters"]["value"] == 0.0
    assert got["t0.75.over_split_participants"]["value"] == 0.0
    assert got["t0.75.n_participants"]["value"] == 3.0
    assert got["t0.95.bcubed_precision"]["value"] == pytest.approx(1.0)
    assert got["t0.95.bcubed_recall"]["value"] == pytest.approx(0.5)
    assert got["t0.95.over_split_participants"]["value"] == 3.0


def test_main_cluster_writes_a_sweep_score_document(bank, tmp_path):
    key, prefix, out = _command_inputs(bank, tmp_path, np.random.default_rng(10))
    argv = [
        *prefix,
        "cluster",
        "--set",
        "two",
        "--path",
        key,
        "--thresholds",
        "0.7,0.75",
        "--out",
        str(out),
    ]
    catalog = {f"ami:{r}": _recording(r) for r in ("R1", "R2")}
    assert space.main(argv, catalog=catalog) == 0
    doc = json.loads(next(out.glob("*.score.json")).read_text())
    assert doc["kind"] == "cluster"
    assert doc["aggregate"]["t0.70.bcubed_f1"]["value"] == pytest.approx(1.0)
    assert doc["aggregate"]["t0.75.bcubed_f1"]["value"] == pytest.approx(1.0)


# -- the gate rows ----------------------------------------------------------------------------

_THRESHOLDS = (
    _SCRIPTS.parents[1] / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
)


def _gate(scores_dir, prefix, **metrics):
    import parity_gate
    from parity.report import metric
    from parity.report import score_document

    doc = score_document("voiceprint", "t", {k: metric(v, 9) for k, v in metrics.items()}, {}, {})
    scores = scores_dir / "scores.json"
    scores.write_text(json.dumps(doc))
    code, _ = parity_gate.run(scores, _THRESHOLDS, "voiceprint", prefix)
    return code


def test_the_gate_passes_a_matching_space_and_fails_a_pooling_that_differs(tmp_path):
    assert _gate(tmp_path, "sx3.s2.", pair_min_cosine=0.99) == 0
    assert _gate(tmp_path, "sx3.s2.", pair_min_cosine=0.76) == 1
    assert _gate(tmp_path, "sx3.s5.", sep_margin=0.33) == 0
    assert _gate(tmp_path, "sx3.s5.", sep_margin=-0.01) == 1
    assert _gate(tmp_path, "sx3.s6.", decision_mismatches=0, max_abs_delta_cosine=0.01) == 0
    assert _gate(tmp_path, "sx3.s6.", decision_mismatches=1, max_abs_delta_cosine=0.01) == 1


def test_an_engine_identity_matches_the_diarizer_key_of_the_same_model(bank):
    """``rust-embed`` names the engine's ``repo@rev+recipe``; ``rust-speakrs`` names repo and rev.

    The two are one model and one recipe (the lite-parity legs compare them); another recipe,
    another revision, or a non-engine key without a recipe is refused.
    """
    rng = np.random.default_rng(5)
    rows = {"R1": [("S0", "ami:P0", 60.0, 0.9, _unit(rng)[0])]}
    rec = [_recording("R1")]
    engine = "avencera/speakrs-models@r1+real-frame-cmn"

    def path(producer, repository, revision):
        ident = _identity(producer, "speaker", repository=repository, revision=revision)
        return load_path(bank.layout, bank.speaker_key(ident, rows), rec)

    diarizer = path("rust-speakrs", "avencera/speakrs-models", "r1")
    embed = path("rust-embed", f"{_REPO}/embedding", engine)
    assert "records no recipe" in check_same_space(diarizer, embed)
    assert check_same_space(embed, path("rust-embed", f"{_REPO}/embedding", engine)) == ""
    with pytest.raises(BankError, match="recipe"):
        check_same_space(embed, path("rust-embed", f"{_REPO}/embedding", engine + "2"))
    with pytest.raises(BankError, match="revision"):
        check_same_space(
            embed, path("rust-embed", f"{_REPO}/embedding", engine.replace("r1", "r2"))
        )
    with pytest.raises(BankError, match="records no voiceprint recipe"):
        check_same_space(embed, path("v070-native", "avencera/speakrs-models", "r1"))
