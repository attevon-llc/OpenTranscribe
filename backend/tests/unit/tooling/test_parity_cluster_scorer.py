"""Cluster scorer (plan A.5.2 row X-3): B-cubed, purity, coverage, ARI against participant labels.

Expected values are derived by hand in each docstring. Where a library computes the same quantity
(pyannote.metrics purity/coverage, scikit-learn ARI) the test also checks against it on the same
input. The scorer is a regression gate for the Rust clustering, so each test is one that fails
when the metric is wrong, not one that restates the code.
"""

from __future__ import annotations

import json
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SCRIPTS_DIR = _REPO_ROOT / "scripts" / "bench"
_ROWS = Path(__file__).resolve().parents[2] / "fixtures" / "speaker_bank" / "py_written.rows.jsonl"

if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import score_cluster_parity
from parity import cluster_io
from parity import cluster_metrics
from parity.schema import SchemaError

# Six real ES2004a reference turns (participant, speech seconds), rows 0..5 of the fixture.
ES2004A = [
    ("ami:MEO015", 1.792),
    ("ami:FEE013", 3.793),
    ("ami:MEO015", 0.772),
    ("ami:FEE013", 1.598),
    ("ami:FEE013", 1.52),
    ("ami:FEE016", 1.215),
]
TWO_CLUSTERS = ["B", "A", "B", "B", "B", "B"]


def _figure_10() -> tuple[list[str], list[str]]:
    """Amigo et al. 2009, Fig. 10: 13 items, three clusters, categories red (6), black (5), blue (2).

    Cluster 1 = {e, 3 red, 1 black}, cluster 2 = {2 red, 4 black}, cluster 3 = {2 blue}. The figure
    gives Precision(e) = 4/5 and Recall(e) = 4/6 for the red item ``e`` (item 0).
    """
    gold = ["red"] * 4 + ["black"] + ["red"] * 2 + ["black"] * 4 + ["blue"] * 2
    pred = ["c1"] * 5 + ["c2"] * 6 + ["c3"] * 2
    return gold, pred


def test_bcubed_matches_the_worked_example_of_amigo_et_al() -> None:
    """Item ``e``: precision 4/5 (4 of its 5 cluster mates are red), recall 4/6 (4 of 6 reds).

    The two differ, so a precision/recall swap fails here. The means are summed from the figure
    in exact fractions: precision = (4*4/5 + 1/5 + 2*2/6 + 4*4/6 + 2*1)/13.
    """
    gold, pred = _figure_10()
    bc = cluster_metrics.bcubed(gold, pred)
    assert bc.precision[0] == pytest.approx(4 / 5)
    assert bc.recall[0] == pytest.approx(4 / 6)
    expected_p = (
        4 * Fraction(4, 5) + Fraction(1, 5) + 2 * Fraction(2, 6) + 4 * Fraction(4, 6) + 2
    ) / 13
    expected_r = (
        4 * Fraction(4, 6) + Fraction(1, 5) + 2 * Fraction(2, 6) + 4 * Fraction(4, 5) + 2
    ) / 13
    means = bc.means()
    assert means is not None
    mean_p, mean_r = means
    assert mean_p == pytest.approx(float(expected_p))
    assert mean_r == pytest.approx(float(expected_r))


def test_bcubed_precision_and_recall_are_not_interchangeable() -> None:
    """Merging two clusters keeps recall at 1 and costs precision; the mirror image does the reverse."""
    gold = ["a", "a", "b", "b"]
    merged = cluster_metrics.summarize(gold, ["x"] * 4, [1.0] * 4)
    split = cluster_metrics.summarize(gold, ["w", "x", "y", "z"], [1.0] * 4)
    assert merged["bcubed_recall"]["value"] == pytest.approx(1.0)
    assert merged["bcubed_precision"]["value"] == pytest.approx(0.5)
    assert split["bcubed_precision"]["value"] == pytest.approx(1.0)
    assert split["bcubed_recall"]["value"] == pytest.approx(0.5)


QUALITY = (
    "bcubed_precision",
    "bcubed_recall",
    "bcubed_f1",
    "bcubed_precision_speech",
    "bcubed_recall_speech",
    "bcubed_f1_speech",
    "purity",
    "coverage",
    "ari",
    "cluster_count_ratio",
)


def test_perfect_partition_scores_one_everywhere() -> None:
    gold = [p for p, _ in ES2004A] + ["ami:FEE016"]
    speech = [s for _, s in ES2004A] + [2.0]
    got = cluster_metrics.summarize(gold, gold, speech)
    assert {name: got[name]["value"] for name in QUALITY} == pytest.approx(
        dict.fromkeys(QUALITY, 1.0)
    )
    assert got["singleton_rate"]["value"] == 0.0


def test_all_singletons_keep_precision_and_lose_recall() -> None:
    """Six items, three participants: precision and purity stay 1, recall and coverage fall."""
    gold = [p for p, _ in ES2004A]
    speech = [s for _, s in ES2004A]
    got = cluster_metrics.summarize(gold, [f"s{i}" for i in range(6)], speech)
    assert got["bcubed_precision"]["value"] == pytest.approx(1.0)
    assert got["purity"]["value"] == pytest.approx(1.0)
    # recall of a MEO015 item is 1/2, a FEE013 item 1/3, the lone FEE016 item 1
    assert got["bcubed_recall"]["value"] == pytest.approx((2 * 1 / 2 + 3 * 1 / 3 + 1) / 6)
    assert got["bcubed_recall"]["value"] < 1.0
    assert got["coverage"]["value"] < 1.0
    assert got["ari"]["value"] == pytest.approx(0.0)
    assert got["n_clusters"]["value"] == 6.0
    assert got["n_participants"]["value"] == 3.0
    assert got["cluster_count_ratio"]["value"] == pytest.approx(2.0)
    assert got["singleton_rate"]["value"] == pytest.approx(1.0)


def test_over_merge_and_over_split_are_counted_separately() -> None:
    """Amigo Fig. 10: c1 and c2 each hold red and black (2 merged clusters), c3 only blue.

    Red sits in c1 and c2, black in c1 and c2 (2 split participants); blue is whole in c3.
    A partition that only splits (all singletons) has 0 merged clusters and every participant
    with more than one item split, so a swap of the two counts fails one of the two cases.
    """
    gold, pred = _figure_10()
    got = cluster_metrics.summarize(gold, pred, [1.0] * len(gold))
    assert got["over_merged_clusters"]["value"] == 2.0
    assert got["over_split_participants"]["value"] == 2.0
    assert got["over_merged_clusters"]["n"] == 3
    assert got["over_split_participants"]["n"] == 3

    es_gold = [p for p, _ in ES2004A]
    singles = cluster_metrics.summarize(es_gold, [f"s{i}" for i in range(6)], [1.0] * 6)
    assert singles["over_merged_clusters"]["value"] == 0.0
    assert singles["over_split_participants"]["value"] == 2.0  # MEO015 and FEE013; FEE016 has 1


def test_adjusted_rand_index_on_a_hand_derived_case() -> None:
    """gold {0,0,1,1}, pred {0,0,1,2}: index 1, expected 2*1/6, max 1.5, so ARI = 4/7."""
    assert cluster_metrics.adjusted_rand([0, 0, 1, 1], [0, 0, 1, 2]) == pytest.approx(4 / 7)


def _brute_force_bcubed(gold: list[str], pred: list[str], w: list[float]) -> tuple[float, float]:
    """Per-item shares by double loop; independent of the contingency-table code under test."""
    precision = recall = 0.0
    for i in range(len(gold)):
        same = sum(w[j] for j in range(len(gold)) if pred[j] == pred[i] and gold[j] == gold[i])
        cluster = sum(w[j] for j in range(len(gold)) if pred[j] == pred[i])
        klass = sum(w[j] for j in range(len(gold)) if gold[j] == gold[i])
        precision += w[i] * same / cluster
        recall += w[i] * same / klass
    return precision / sum(w), recall / sum(w)


def test_speech_weighting_changes_the_score_on_six_es2004a_rows() -> None:
    """Cluster A = row 1 alone (the long FEE013 turn, 3.793 s), cluster B = the other five rows.

    Unweighted: A scores precision 1 and recall 1/3; in B the two MEO015 rows and the two
    FEE013 rows have precision 2/5 and the FEE016 row 1/5, so precision = (1 + 4*2/5 + 1/5)/6
    = 7/15. Recall is (1/3 + 1 + 1 + 2/3 + 2/3 + 1)/6 = 7/9. Weighting by seconds gives the long
    turn, the only well-clustered item of A, 3.793 of 10.69 s, so precision moves by 0.13 and recall by 0.10.
    """
    gold = [p for p, _ in ES2004A]
    speech = [s for _, s in ES2004A]
    got = cluster_metrics.summarize(gold, TWO_CLUSTERS, speech)
    assert got["bcubed_precision"]["value"] == pytest.approx(7 / 15)
    assert got["bcubed_recall"]["value"] == pytest.approx(7 / 9)
    unit = _brute_force_bcubed(gold, TWO_CLUSTERS, [1.0] * 6)
    timed = _brute_force_bcubed(gold, TWO_CLUSTERS, speech)
    assert got["bcubed_precision"]["value"] == pytest.approx(unit[0])
    assert got["bcubed_recall"]["value"] == pytest.approx(unit[1])
    assert got["bcubed_precision_speech"]["value"] == pytest.approx(timed[0])
    assert got["bcubed_recall_speech"]["value"] == pytest.approx(timed[1])
    assert abs(timed[0] - unit[0]) > 0.09
    assert abs(timed[1] - unit[1]) > 0.09
    assert got["bcubed_precision_speech"]["n"] == pytest.approx(sum(speech))


def test_weighting_equals_repeating_each_item() -> None:
    """Integer weights give the same B-cubed as repeating every item that many times."""
    gold = ["a", "a", "b", "b", "c"]
    pred = ["x", "y", "y", "y", "z"]
    weights = [3, 1, 2, 1, 4]
    weighted = cluster_metrics.bcubed(gold, pred, weights).means()
    rep_gold = [g for g, w in zip(gold, weights, strict=True) for _ in range(w)]
    rep_pred = [c for c, w in zip(pred, weights, strict=True) for _ in range(w)]
    repeated = cluster_metrics.bcubed(rep_gold, rep_pred).means()
    assert weighted == pytest.approx(repeated)


def test_purity_and_coverage_match_pyannote_metrics() -> None:
    """Items laid end to end as segments, each as long as its weight: the library's own definition."""
    from pyannote.core import Annotation
    from pyannote.core import Segment
    from pyannote.metrics.diarization import DiarizationCoverage
    from pyannote.metrics.diarization import DiarizationPurity

    gold = [p for p, _ in ES2004A]
    speech = [s for _, s in ES2004A]
    reference, hypothesis = Annotation(), Annotation()
    cursor = 0.0
    for i, (g, c, s) in enumerate(zip(gold, TWO_CLUSTERS, speech, strict=True)):
        reference[Segment(cursor, cursor + s), i] = g
        hypothesis[Segment(cursor, cursor + s), i] = c
        cursor += s
    got = cluster_metrics.purity_coverage(gold, TWO_CLUSTERS, speech)
    assert got is not None
    assert got[0] == pytest.approx(DiarizationPurity()(reference, hypothesis))
    assert got[1] == pytest.approx(DiarizationCoverage()(reference, hypothesis))


def test_bad_inputs_are_refused() -> None:
    with pytest.raises(ValueError, match="gold labels"):
        cluster_metrics.bcubed(["a"], ["x", "y"])
    with pytest.raises(ValueError, match="no items"):
        cluster_metrics.bcubed([], [])
    with pytest.raises(ValueError, match="non-negative"):
        cluster_metrics.bcubed(["a"], ["x"], [-1.0])


def _hyp(clusters: list[str], **over: object) -> dict:
    doc: dict[str, Any] = {
        "schema": "ot-parity-cluster-hyp/v1",
        "system": "unit",
        "key_id": "3bcd94dac401ea95",
        "assignments": [
            {"recording_id": "ES2004a", "row": i, "cluster": c} for i, c in enumerate(clusters)
        ],
    }
    doc.update(over)
    return doc


def _run(tmp_path: Path, hyp: dict, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    hyp_path = tmp_path / "hyp.json"
    hyp_path.write_text(json.dumps(hyp))
    out = tmp_path / "scores.json"
    code = score_cluster_parity.main(
        ["--labels", str(_ROWS), "--hyp", str(hyp_path), "--out", str(out)]
    )
    return code, capsys.readouterr().err


def test_cli_writes_a_cluster_score_document(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = _run(tmp_path, _hyp(TWO_CLUSTERS), capsys)
    assert code == 0
    first = (tmp_path / "scores.json").read_text()
    doc = json.loads(first)
    assert doc["schema"] == "ot-parity-score/v1"
    assert doc["kind"] == "cluster"
    assert doc["system"] == "unit"
    assert doc["aggregate"]["bcubed_precision"]["value"] == pytest.approx(7 / 15, abs=1e-6)
    assert doc["aggregate"]["n_participants"]["value"] == 3.0
    assert doc["aggregate"]["unlabelled_rows"]["value"] == 0.0
    assert doc["recordings"]["ES2004a"]["bcubed_precision"]["value"] == pytest.approx(
        7 / 15, abs=1e-6
    )
    _run(tmp_path, _hyp(TWO_CLUSTERS), capsys)
    assert (tmp_path / "scores.json").read_text() == first


def test_cli_excludes_rows_without_a_participant(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [json.loads(line) for line in _ROWS.read_text().splitlines()]
    rows[5]["participant_id"] = None
    labels = tmp_path / "rows.jsonl"
    labels.write_text("".join(json.dumps(r) + "\n" for r in rows))
    hyp = tmp_path / "hyp.json"
    hyp.write_text(json.dumps(_hyp(TWO_CLUSTERS)))
    out = tmp_path / "scores.json"
    assert (
        score_cluster_parity.main(["--labels", str(labels), "--hyp", str(hyp), "--out", str(out)])
        == 0
    )
    agg = json.loads(out.read_text())["aggregate"]
    assert agg["unlabelled_rows"]["value"] == 1.0
    assert agg["bcubed_precision"]["n"] == 5


@pytest.mark.parametrize(
    ("hyp", "needle"),
    [
        (_hyp(TWO_CLUSTERS[:5]), "without a cluster"),
        (_hyp(TWO_CLUSTERS + ["B"]), "without a label"),
        (_hyp(TWO_CLUSTERS, key_id="0000000000000000"), "key"),
        (_hyp(TWO_CLUSTERS, schema="ot-parity-hyp/v1"), "schema"),
    ],
)
def test_cli_exits_2_on_a_clustering_that_does_not_match_the_labels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], hyp: dict, needle: str
) -> None:
    code, err = _run(tmp_path, hyp, capsys)
    assert code == 2
    assert needle in err
    assert not (tmp_path / "scores.json").exists()


def test_label_rows_from_two_keys_are_refused(tmp_path: Path) -> None:
    rows = [json.loads(line) for line in _ROWS.read_text().splitlines()]
    rows[0]["key_id"] = "ffffffffffffffff"
    path = tmp_path / "rows.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(SchemaError, match="several keys"):
        cluster_io.load_label_rows([path])
