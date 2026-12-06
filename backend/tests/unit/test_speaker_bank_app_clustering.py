"""The app's placement rules restated over bank vectors (plan rows X-1a, X-2, X-4) and the tool
that clusters a key set with them and hands the result to the cluster scorer."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from typing import cast

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import score_cluster_parity
from speaker_bank import app_clustering
from speaker_bank import keys
from speaker_bank import recluster
from speaker_bank import store
from speaker_bank.agreement import differing_slots


def _vectors(seed: int, n: int, dim: int = 64, groups: int = 12, noise: float = 0.9) -> np.ndarray:
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(groups, dim))
    return (centres[rng.integers(0, groups, n)] + noise * rng.normal(size=(n, dim))).astype(
        np.float32
    )


def test_the_batch_rule_equals_the_apps_own_function_on_the_cpu() -> None:
    """X-1a: the restatement and ``compute_similarity_groups`` (its float32 CPU branch) agree."""
    from app.services.clustering.similarity import compute_similarity_groups

    vectors = _vectors(seed=5, n=150)
    ids = list(range(len(vectors)))
    groups = compute_similarity_groups(
        cast(Any, None), vectors.tolist(), ids, 0.75, lambda *a, **k: None
    )
    app = np.empty(len(vectors), dtype=np.int64)
    for label, members in groups.items():
        app[members] = label
    ours = app_clustering.complete_linkage_groups(app_clustering.similarity_matrix(vectors), 0.75)
    assert 1 < len(set(ours.tolist())) < len(vectors)
    assert differing_slots(ours, app) == 0


def test_the_float16_branch_moves_pairs_across_the_threshold() -> None:
    """X-2: half-precision similarities land on the other side of 0.75 for some pairs; float32
    against itself never does (a no-op emulation fails the first assertion)."""
    vectors = _vectors(seed=2, n=400, groups=40, noise=0.7)
    wide = app_clustering.similarity_matrix(vectors, "fp32")
    narrow = app_clustering.similarity_matrix(vectors, "fp16")
    assert app_clustering.flipped_pairs(wide, wide, 0.75) == 0
    assert app_clustering.flipped_pairs(wide, narrow, 0.75) > 0
    assert 1e-5 < float(np.abs(wide - narrow).max()) < 5e-3
    assert narrow.dtype == np.float32


def test_the_online_rule_disagrees_with_complete_linkage_on_a_chain() -> None:
    """X-4: a at 0, b at 30, c at 50 degrees. Placed in order, c joins the a+b centroid (cos 35
    degrees = 0.82 >= 0.75); complete linkage refuses it because a-c is cos 50 = 0.64."""
    angles = np.radians([0.0, 30.0, 50.0])
    points = np.stack([np.cos(angles), np.sin(angles)], axis=1)
    online = app_clustering.nearest_centroid_groups(points, 0.75)
    batch = app_clustering.complete_linkage_groups(app_clustering.similarity_matrix(points), 0.75)
    assert len(set(online.tolist())) == 1
    assert len(set(batch.tolist())) == 2


def test_the_online_rule_depends_on_arrival_order() -> None:
    """Arrival order c, a, b: a does not join c (cos 50 = 0.64), then b joins a (0.87 > 0.82)."""
    angles = np.radians([0.0, 30.0, 50.0])
    points = np.stack([np.cos(angles), np.sin(angles)], axis=1)
    forward = app_clustering.nearest_centroid_groups(points, 0.75, order=[0, 1, 2])
    reverse = app_clustering.nearest_centroid_groups(points, 0.75, order=[2, 0, 1])
    assert len(set(forward.tolist())) != len(set(reverse.tolist()))
    with pytest.raises(ValueError, match="permutation"):
        app_clustering.nearest_centroid_groups(points, 0.75, order=[0, 1])


def test_unknown_precision_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown precision"):
        app_clustering.similarity_matrix(np.eye(3), cast(Any, "fp8"))


# --------------------------------------------------------------------------------------------
# The tool, end to end into the scorer
# --------------------------------------------------------------------------------------------


@pytest.fixture
def speaker_bank(tmp_path: Path) -> tuple[list[str], Path, str]:
    """A pinned ``speaker`` key set: two recordings, three participants, two vectors each."""
    identity = {
        "producer": "v070-native",
        "kind": "speaker",
        "embedding_model": keys.model_ref("m", "repo", "rev", {"w.bin": "a" * 64}),
        "segmentation": {
            "kind": "model",
            **keys.model_ref("s", "repo", "rev", {"s.bin": "b" * 64}),
        },
        "policy": keys.make_policy(
            "speaker_system", normalisation="l2", math="fp32", execution="cpu"
        ),
    }
    doc = keys.key_document(identity, stages_available=["vectors"], provenance={})
    layout = store.Layout(tmp_path / "bank")
    store.publish(layout, layout.key_json(doc["key_id"]), store.dump_json(doc))
    axes = np.eye(8, dtype=np.float32)
    plan = {"REC1": ["p1", "p2", "p3"], "REC2": ["p1", "p2", "p3"]}
    for rid, people in plan.items():
        rng = np.random.default_rng(len(rid) + int(rid[-1]))
        vectors = np.stack([axes[int(p[1]) - 1] + 0.01 * rng.normal(size=8) for p in people])
        vectors = (vectors / np.linalg.norm(vectors, axis=1, keepdims=True)).astype(np.float32)
        rows = [
            {
                "row": i, "kind": "speaker", "key_id": doc["key_id"], "dataset": "ami",
                "split": "test", "recording_id": rid, "recording_sha256": "f" * 64,
                "participant_id": f"ami:{p}", "speech_s": 10.0 + i,
            }
            for i, p in enumerate(people)
        ]  # fmt: skip
        header = store.rows_schema_header(doc["key_id"])
        store.publish(
            layout,
            layout.recording_file(doc["key_id"], "ami", rid, "safetensors"),
            store.tensors_bytes({"vectors": vectors}, header),
        )
        store.publish(
            layout,
            layout.recording_file(doc["key_id"], "ami", rid, "rows.jsonl"),
            store.dump_jsonl(rows),
        )
    manifest, keys_path = tmp_path / "bank.sha256", tmp_path / "keys.json"
    store.append_manifest(layout, manifest, keys_path)
    common = ["--root", str(layout.root), "--manifest", str(manifest), "--keys", str(keys_path)]
    return common, layout.key_dir(doc["key_id"]), doc["key_id"]


def test_recluster_feeds_the_scorer_a_perfect_partition(
    tmp_path: Path, speaker_bank: tuple[list[str], Path, str]
) -> None:
    common, key_dir, key_id = speaker_bank
    hyp, scores = tmp_path / "clusters.json", tmp_path / "scores.json"
    assert recluster.main(["--key", key_id, "--out", str(hyp), *common]) == 0
    doc = json.loads(hyp.read_text())
    assert doc["system"] == "app-complete-fp32"
    assert len(doc["assignments"]) == 6
    assert (
        score_cluster_parity.main(
            ["--labels", str(key_dir), "--hyp", str(hyp), "--out", str(scores)]
        )
        == 0
    )
    agg = json.loads(scores.read_text())["aggregate"]
    assert agg["bcubed_f1"]["value"] == 1.0
    assert agg["ari"]["value"] == 1.0
    assert agg["n_clusters"]["value"] == 3.0


def test_recluster_reports_the_float16_effect(
    tmp_path: Path, speaker_bank: tuple[list[str], Path, str]
) -> None:
    common, _, key_id = speaker_bank
    report = tmp_path / "report.json"
    argv = ["--key", key_id, "--precision", "fp16", "--report", str(report), *common]
    assert recluster.main(argv) == 0
    effect = json.loads(report.read_text())["fp16_effect"]
    assert set(effect) == {
        "flipped_pairs",
        "max_abs_similarity_error",
        "items_changing_cluster",
        "clusters_fp32",
    }
    assert effect["clusters_fp32"] == 3


def test_recluster_refuses_a_missing_key(
    tmp_path: Path, speaker_bank: tuple[list[str], Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    common, _, _ = speaker_bank
    assert (
        recluster.main(["--key", "0000000000000000", "--report", str(tmp_path / "r.json"), *common])
        == 1
    )
    assert "no key set" in capsys.readouterr().err


def test_only_the_files_that_are_read_must_be_pinned(
    tmp_path: Path, speaker_bank: tuple[list[str], Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Another lane exporting a recording into the same key must not block a run that does not read
    it, and a run that does read an unpinned file is refused."""
    common, key_dir, key_id = speaker_bank
    newcomer = key_dir / "ami" / "REC3.safetensors"
    newcomer.write_bytes((key_dir / "ami" / "REC1.safetensors").read_bytes())
    report = tmp_path / "r.json"
    only = ["--key", key_id, "--recordings", "REC1,REC2", "--report", str(report), *common]
    assert recluster.main(only) == 0
    assert recluster.main(["--key", key_id, "--report", str(report), *common]) == 1
    assert "NOT PINNED sets/" in capsys.readouterr().err
