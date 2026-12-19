"""The clustering swap (plan rows W-3, W-4, W-5): centroid AHC at two float widths, two flat cuts,
label-matched agreement, and the cells that run a clustering over stored embeddings.

CPU only. The Python cell runs the PyAnnote fork's own ``VBxClustering`` on synthetic embeddings
through a synthetic PLDA (identity-like transforms), so no model weights are needed.

The fork lives only in the pinned v0.7.0 image, not in the host venv. The tests that need it carry
``v070_image`` and run there (the bench and release path)::

    scripts/bench/run-in-v070.sh --pytest -m pytest --noconftest -p no:cacheprovider -o addopts= \\
        -m v070_image backend/tests/unit/tooling/test_speaker_bank_swap.py

On a host without the fork they skip, and the container gate deselects them (``host_venv_only``).
"""

from __future__ import annotations

import json
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from scipy.cluster.hierarchy import fcluster
from scipy.cluster.hierarchy import linkage
from scipy.spatial.distance import pdist
from speaker_bank import cluster_cells
from speaker_bank import keys
from speaker_bank import store
from speaker_bank import swap
from speaker_bank.agreement import differing_slots
from speaker_bank.agreement import matched_slots
from speaker_bank.centroid_ahc import centroid_linkage
from speaker_bank.centroid_ahc import flat_cut
from speaker_bank.errors import BankError


@pytest.fixture
def pyannote_fork() -> None:
    """Skip inside the test, never at module level: the fork exists only in the v0.7.0 image."""
    pytest.importorskip(
        "pyannote.audio",
        reason="the PyAnnote fork is in the v0.7.0 image: scripts/bench/run-in-v070.sh",
    )


def _points(seed: int = 7, n: int = 60) -> np.ndarray:
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(4, 16))
    rows = centres[rng.integers(0, 4, n)] + 0.45 * rng.normal(size=(n, 16))
    unit: np.ndarray = rows / np.linalg.norm(rows, axis=1, keepdims=True)
    return unit


# --------------------------------------------------------------------------------------------
# Centroid linkage and the two flat cuts
# --------------------------------------------------------------------------------------------


def test_float64_centroid_linkage_equals_scipy() -> None:
    """In float64 the restated Lance-Williams loop is scipy's: heights, sizes and the partition."""
    condensed = pdist(_points(), metric="euclidean")
    ours = centroid_linkage(condensed, np.float64)
    theirs = linkage(condensed, method="centroid")
    np.testing.assert_allclose(np.sort(ours[:, 2]), np.sort(theirs[:, 2]), rtol=1e-9, atol=1e-12)
    assert ours[-1, 3] == len(_points())
    for t in (0.5, 0.8, 1.0):
        assert differing_slots(flat_cut(ours, t, "scipy"), fcluster(theirs, t, "distance")) == 0


def test_float32_linkage_is_computed_in_float32() -> None:
    """The width is honoured: float32 heights differ from float64 by rounding, and stay close."""
    condensed = pdist(_points(seed=3, n=80), metric="euclidean")
    wide = centroid_linkage(condensed, np.float64)[:, 2]
    narrow = centroid_linkage(condensed, np.float32)[:, 2]
    assert not np.array_equal(wide, narrow)
    np.testing.assert_allclose(np.sort(narrow), np.sort(wide), rtol=1e-4, atol=1e-5)


def _inversion() -> np.ndarray:
    """A at (-0.5, 0), B at (0.5, 0), C above their centroid: A-B merge at 1.0, then C joins the
    A-B centroid at 0.8746 (below 1.0), the inversion of plan A.3.3."""
    return np.array([[-0.5, 0.0], [0.5, 0.0], [0.0, 0.8746]])


def test_flat_cut_rules_differ_on_an_inversion() -> None:
    """At t = 0.9 scipy asks for the largest height in a subtree (1.0) and keeps three clusters;
    speakrs' root-height rule sees the root at 0.8746 and returns one."""
    z = centroid_linkage(pdist(_inversion()), np.float64)
    assert sorted(np.round(z[:, 2], 4)) == [0.8746, 1.0]
    assert len(set(flat_cut(z, 0.9, "scipy").tolist())) == 3
    assert len(set(flat_cut(z, 0.9, "root-height").tolist())) == 1
    assert len(set(flat_cut(z, 1.1, "scipy").tolist())) == 1


def test_flat_cut_rules_agree_when_the_dendrogram_is_monotone() -> None:
    z = linkage(pdist(_points()), method="complete")  # complete linkage never inverts
    for t in (0.4, 0.8, 1.2):
        assert differing_slots(flat_cut(z, t, "scipy"), flat_cut(z, t, "root-height")) == 0


def test_an_unknown_rule_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown flat-cut rule"):
        flat_cut(centroid_linkage(pdist(_inversion()), np.float64), 0.9, "kodama")


# --------------------------------------------------------------------------------------------
# Agreement after optimal label mapping
# --------------------------------------------------------------------------------------------


def test_agreement_ignores_label_names_and_counts_real_moves() -> None:
    a = np.array([0, 0, 1, 1, 2, 2])
    assert matched_slots(a, np.array([5, 5, 9, 9, 3, 3])) == 6
    assert matched_slots(a, np.array([5, 5, 9, 9, 3, 9])) == 5
    assert differing_slots(a, np.zeros(6, dtype=int)) == 4
    with pytest.raises(ValueError, match="differ in shape"):
        matched_slots(a, a[:3])


# --------------------------------------------------------------------------------------------
# Cells over stored embeddings
# --------------------------------------------------------------------------------------------

CHUNKS, FRAMES, DIM = 12, 589, 256


def _synthetic_chunk_set() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Three speakers on disjoint third-of-chunk frame ranges, embeddings at three fixed
    directions plus noise; chunk ``c`` rotates which local slot holds which speaker."""
    rng = np.random.default_rng(11)
    centres = rng.normal(size=(3, DIM))
    segmentation = np.zeros((CHUNKS, FRAMES, 3), dtype=np.uint8)
    embeddings = np.zeros((CHUNKS, 3, DIM), dtype=np.float32)
    truth = np.zeros((CHUNKS, 3), dtype=np.int32)
    for c in range(CHUNKS):
        for slot in range(3):
            speaker = (slot + c) % 3
            segmentation[c, speaker * 196 : (speaker + 1) * 196, slot] = 1
            embeddings[c, slot] = centres[speaker] + 0.05 * rng.normal(size=DIM)
            truth[c, slot] = speaker
    return segmentation, embeddings, np.arange(CHUNKS, dtype=np.float64), truth


def _write_plda(folder: Path) -> Path:
    """Identity-like PLDA files in the format ``pyannote.audio.core.plda.PLDA`` loads."""
    folder.mkdir(parents=True, exist_ok=True)
    np.savez(
        folder / "xvec_transform.npz",
        mean1=np.zeros(DIM),
        mean2=np.zeros(128),
        lda=np.eye(DIM)[:, :128],
    )
    np.savez(folder / "plda.npz", mu=np.zeros(128), tr=np.eye(128), psi=np.linspace(2.0, 0.5, 128))
    return folder


def _artifacts(tmp_path: Path) -> tuple[cluster_cells.Artifacts, np.ndarray]:
    segmentation, embeddings, starts, truth = _synthetic_chunk_set()
    return (
        cluster_cells.Artifacts(tmp_path / "x.safetensors", embeddings, segmentation, starts, {}),
        truth,
    )


@pytest.mark.host_venv_only
@pytest.mark.v070_image
@pytest.mark.usefixtures("pyannote_fork")
@pytest.mark.parametrize("cell", ["pyannote", "pyannote:root-height", "pyannote:scipy:f32"])
def test_python_cell_recovers_three_speakers_with_the_forks_clustering(
    tmp_path: Path, cell: str
) -> None:
    art, truth = _artifacts(tmp_path)
    out = cluster_cells.python_cell(
        art, cluster_cells.parse_cell(cell), _write_plda(tmp_path / "plda")
    )
    assert out.hard_clusters.shape == (CHUNKS, 3)
    assert matched_slots(out.hard_clusters.ravel(), truth.ravel()) == CHUNKS * 3
    assert out.ahc is not None
    assert len(set(out.ahc.tolist())) == 3


@pytest.mark.host_venv_only
@pytest.mark.v070_image
@pytest.mark.usefixtures("pyannote_fork")
def test_ahc_primitives_are_swapped_for_the_run_and_restored_after(tmp_path: Path) -> None:
    """The fork's module globals change inside the context and are the originals afterwards."""
    import pyannote.audio.pipelines.clustering as fork

    original = (fork.linkage, fork.fcluster)
    art, _ = _artifacts(tmp_path)
    cluster_cells.python_cell(
        art, cluster_cells.parse_cell("pyannote:root-height:f32"), _write_plda(tmp_path / "plda")
    )
    assert (fork.linkage, fork.fcluster) == original


def test_cell_specs_are_validated() -> None:
    assert cluster_cells.parse_cell("pyannote").label == "pyannote"
    assert cluster_cells.parse_cell("pyannote:root-height").label == "pyannote:root-height:f64"
    assert cluster_cells.parse_cell("rust").label == "rust"
    for bad in ("kmeans", "pyannote:median", "pyannote:scipy:f16", "rust:scipy", "a:b:c:d"):
        with pytest.raises(BankError):
            cluster_cells.parse_cell(bad)


@pytest.mark.host_venv_only
@pytest.mark.v070_image
@pytest.mark.usefixtures("pyannote_fork")
def test_turns_are_rebuilt_from_hard_clusters(tmp_path: Path) -> None:
    """One chunk, slot 0 on for frames 100-199 in cluster 4: one SPEAKER turn of about 1.7 s."""
    segmentation = np.zeros((1, FRAMES, 3), dtype=np.uint8)
    segmentation[0, 100:200, 0] = 1
    art = cluster_cells.Artifacts(
        tmp_path / "x.safetensors",
        np.zeros((1, 3, DIM), np.float32),
        segmentation,
        np.zeros(1),
        {},
    )
    turns = cluster_cells.turns_from_clusters(art, np.array([[0, -2, -2]], dtype=np.int32))
    assert len(turns) == 1
    start, end, label = turns[0]
    assert label == "SPEAKER_00"
    assert start == pytest.approx(100 * 0.016875, abs=0.05)
    assert end - start == pytest.approx(100 * 0.016875, abs=0.05)


# --------------------------------------------------------------------------------------------
# The tool: verify first, then run every cell and report agreement
# --------------------------------------------------------------------------------------------

_STUB = textwrap.dedent(
    """
    import argparse
    import numpy as np
    from safetensors.numpy import load_file, save_file

    ap = argparse.ArgumentParser()
    ap.add_argument("--artifacts")
    ap.add_argument("--out")
    ap.add_argument("--move-one", action="store_true")
    args = ap.parse_args()
    out = (load_file(args.artifacts)["hard_clusters"].astype(np.int32) + 7) % 11  # other names
    if args.move_one:
        out[0, 0] = (out[0, 0] + 1) % 11
    save_file({"hard_clusters": out}, args.out)
    """
)


@dataclass(frozen=True)
class Bank:
    key: str
    common: list[str]
    report: Path
    path: Path
    rust_command: str


@pytest.fixture
def bank(tmp_path: Path) -> Bank:
    """A bank root with one pinned ``chunk`` key set of synthetic embeddings."""
    segmentation, embeddings, starts, truth = _synthetic_chunk_set()
    identity = {
        "producer": "v070-pyannote",
        "kind": "chunk",
        "embedding_model": keys.model_ref("m", "repo", "rev", {"w.bin": "a" * 64}),
        "segmentation": {
            "kind": "model",
            **keys.model_ref("s", "repo", "rev", {"s.bin": "b" * 64}),
        },
        "policy": keys.make_policy(
            "chunk", normalisation="none", math="fp32", execution="cpu", step_s=1.0
        ),
    }
    doc = keys.key_document(identity, stages_available=["hard_clusters"], provenance={})
    layout = store.Layout(tmp_path / "bank")
    store.publish(layout, layout.key_json(doc["key_id"]), store.dump_json(doc))
    tensors = {
        "segmentation_u8": segmentation,
        "embeddings": embeddings,
        "chunk_start_s": starts,
        "hard_clusters": truth,
    }
    path = layout.recording_file(doc["key_id"], "ami", "ES2004a", "safetensors")
    store.publish(
        layout, path, store.tensors_bytes(tensors, store.rows_schema_header(doc["key_id"]))
    )
    manifest, keys_path = tmp_path / "bank.sha256", tmp_path / "keys.json"
    store.append_manifest(layout, manifest, keys_path)
    stub = tmp_path / "rust_stub.py"
    stub.write_text(_STUB)
    common = [
        *("--root", str(layout.root), "--manifest", str(manifest), "--keys", str(keys_path)),
        *("--plda-dir", str(_write_plda(tmp_path / "plda"))),
        *("--rust-command", f"{sys.executable} {stub}"),
        *("--out", str(tmp_path / "report.json")),
    ]
    return Bank(doc["key_id"], common, tmp_path / "report.json", path, f"{sys.executable} {stub}")


@pytest.mark.host_venv_only
@pytest.mark.v070_image
@pytest.mark.usefixtures("pyannote_fork")
def test_the_tool_reports_agreement_between_every_pair_of_cells(
    bank: Bank, capsys: pytest.CaptureFixture[str]
) -> None:
    code = swap.main(["--emb", bank.key, "--cell", "pyannote", "--cell", "rust", *bank.common])
    assert code == 0
    report = json.loads(bank.report.read_text())
    assert report["schema"] == "ot-speaker-bank-swap/v1"
    rec = report["recordings"]["ami:ES2004a"]
    assert rec["active_slots"] == CHUNKS * 3
    for pair in ("stored|pyannote", "stored|rust", "pyannote|rust"):
        assert rec["agreement"][pair] == {"matched": CHUNKS * 3, "slots": CHUNKS * 3}
    assert report["pooled"]["agreement"]["pyannote|rust"]["agreement"] == 1.0
    assert "pyannote|rust: 36/36 slots agree" in capsys.readouterr().out


def test_the_tool_exposes_a_cell_that_disagrees(bank: Bank) -> None:
    """A Rust stand-in that moves one slot to another cluster must show up as 35 of 36."""
    common = [*bank.common, "--rust-command", bank.rust_command + " --move-one"]
    assert swap.main(["--emb", bank.key, "--cell", "rust", *common]) == 0
    rec = json.loads(bank.report.read_text())["recordings"]["ami:ES2004a"]
    assert rec["agreement"]["stored|rust"] == {"matched": CHUNKS * 3 - 1, "slots": CHUNKS * 3}


def test_the_tool_refuses_a_key_set_that_differs_from_the_manifest(
    bank: Bank, capsys: pytest.CaptureFixture[str]
) -> None:
    path = bank.path
    path.chmod(0o644)
    data = bytearray(path.read_bytes())
    data[-1] ^= 0xFF
    path.write_bytes(bytes(data))
    code = swap.main(["--emb", bank.key, "--cell", "rust", *bank.common])
    assert code == 1
    assert "MISMATCH" in capsys.readouterr().err


def test_a_failing_rust_command_is_a_refusal_not_a_report(
    bank: Bank, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    common = [*bank.common, "--rust-command", f"{sys.executable} -c raise SystemExit(3)"]
    assert swap.main(["--emb", bank.key, "--cell", "rust", *common]) == 1
    assert "rust clustering failed" in capsys.readouterr().err
    assert not bank.report.exists()


def test_the_package_never_loads_pickles() -> None:
    """The bank's rule (no pickle) holds for the swap modules too."""
    for name in ("swap", "cluster_cells", "centroid_ahc", "agreement"):
        text = (_SCRIPTS / "speaker_bank" / f"{name}.py").read_text()
        assert "pickle" not in text
        assert "allow_pickle" not in text
        assert "torch.load" not in text
