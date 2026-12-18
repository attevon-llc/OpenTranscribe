"""parity_gate.py compares a score file with the committed baseline under per-family tolerances."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

_GATE = Path(__file__).resolve().parents[3] / "scripts" / "bench" / "parity_gate.py"
_THRESHOLDS_FILE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "results"
    / "benchmark-corpus"
    / "parity_thresholds.json"
)


def _scores(**values: float) -> dict:
    return {
        "schema": "ot-parity-score/v1",
        "recordings": {},
        "aggregate": {name: {"value": v, "n": 100} for name, v in values.items()},
    }


def _write(path: Path, doc: dict) -> Path:
    path.write_text(json.dumps(doc))
    return path


def _rules(baseline: Path, **rules: dict) -> dict:
    return {
        "schema": "ot-parity-thresholds/v1",
        "metrics": {
            key: {
                "metric": key.split(".", 1)[1],
                "family": key.split(".", 1)[0],
                "baseline": f"{baseline}#{key.split('.', 1)[1]}",
                **rule,
            }
            for key, rule in rules.items()
        },
    }


def _run(
    tmp_path: Path,
    scores: dict,
    thresholds: dict,
    family: str,
    report: Path | None = None,
    prefix: str | None = None,
):
    args = [
        sys.executable,
        str(_GATE),
        "--scores",
        str(_write(tmp_path / "scores.json", scores)),
        "--thresholds",
        str(_write(tmp_path / "thr.json", thresholds)),
        "--family",
        family,
    ]
    if report:
        args += ["--report", str(report)]
    if prefix:
        args += ["--key-prefix", prefix]
    return subprocess.run(args, capture_output=True, text=True, timeout=60, check=False)


@pytest.fixture
def baseline(tmp_path: Path) -> Path:
    return _write(tmp_path / "baseline.json", _scores(wer=0.100, pct_start_within_200ms=0.90))


def test_gate_passes_on_baseline_fixture(tmp_path, baseline):
    rules = _rules(
        baseline,
        **{
            "whisper.wer": {"direction": "lower_is_better", "max_delta_abs": 0.003},
            "whisper.pct_start_within_200ms": {
                "direction": "higher_is_better",
                "max_delta_abs": 0.01,
            },
        },
    )
    done = _run(tmp_path, _scores(wer=0.100, pct_start_within_200ms=0.90), rules, "whisper")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "| wer |" in done.stdout


def test_gate_fails_on_planted_regression(tmp_path, baseline):
    rules = _rules(
        baseline, **{"whisper.wer": {"direction": "lower_is_better", "max_delta_abs": 0.003}}
    )
    report = tmp_path / "report.md"
    done = _run(tmp_path, _scores(wer=0.110), rules, "whisper", report)  # +1 pp vs 0.3 pp allowed
    assert done.returncode == 1
    assert "wer" in done.stdout and "FAIL" in done.stdout
    assert "0.003" in report.read_text()


def test_gate_tolerates_a_move_inside_the_allowance(tmp_path, baseline):
    rules = _rules(
        baseline, **{"whisper.wer": {"direction": "lower_is_better", "max_delta_abs": 0.003}}
    )
    assert _run(tmp_path, _scores(wer=0.1029), rules, "whisper").returncode == 0


def test_direction_higher_is_better(tmp_path, baseline):
    rules = _rules(
        baseline,
        **{
            "whisper.pct_start_within_200ms": {
                "direction": "higher_is_better",
                "max_delta_abs": 0.01,
            }
        },
    )
    assert _run(tmp_path, _scores(pct_start_within_200ms=0.88), rules, "whisper").returncode == 1
    assert _run(tmp_path, _scores(pct_start_within_200ms=0.95), rules, "whisper").returncode == 0


def test_absolute_bound_needs_no_baseline(tmp_path):
    rules = {
        "schema": "ot-parity-thresholds/v1",
        "metrics": {
            "parakeet.word_start_median_abs_s": {
                "metric": "word_start_median_abs_s",
                "family": "parakeet",
                "direction": "lower_is_better",
                "bound": 0.080,
            }
        },
    }
    assert _run(tmp_path, _scores(word_start_median_abs_s=0.09), rules, "parakeet").returncode == 1
    assert _run(tmp_path, _scores(word_start_median_abs_s=0.07), rules, "parakeet").returncode == 0


def test_gate_rejects_unknown_schema(tmp_path, baseline):
    rules = _rules(
        baseline, **{"whisper.wer": {"direction": "lower_is_better", "max_delta_abs": 0.003}}
    )
    bad = _scores(wer=0.1)
    bad["schema"] = "ot-parity-score/v9"
    assert _run(tmp_path, bad, rules, "whisper").returncode == 2


def test_missing_metric_is_an_input_error_not_a_pass(tmp_path, baseline):
    rules = _rules(
        baseline, **{"whisper.wer": {"direction": "lower_is_better", "max_delta_abs": 0.003}}
    )
    assert _run(tmp_path, _scores(cpwer=0.1), rules, "whisper").returncode == 2


def test_family_without_rules_is_an_input_error(tmp_path, baseline):
    rules = _rules(
        baseline, **{"whisper.wer": {"direction": "lower_is_better", "max_delta_abs": 0.003}}
    )
    assert _run(tmp_path, _scores(wer=0.1), rules, "diar").returncode == 2


def _prefixed_rules() -> dict:
    """Two native-Whisper groups and one plain whisper rule, all in the family ``whisper``."""

    def rule(metric: str, bound: float) -> dict:
        return {
            "metric": metric,
            "family": "whisper",
            "direction": "lower_is_better",
            "bound": bound,
        }

    return {
        "schema": "ot-parity-thresholds/v1",
        "metrics": {
            "whisper.wer": rule("wer", 0.5),
            "wn.set_a.wer": rule("wer", 0.1),
            "wn.set_b.wer": rule("wer", 0.3),
        },
    }


def test_key_prefix_gates_one_group_of_a_family(tmp_path):
    scores = _scores(wer=0.2)  # inside set_b's 0.3, outside set_a's 0.1

    def run(prefix: str):
        return _run(tmp_path, scores, _prefixed_rules(), "whisper", prefix=prefix)

    assert run("wn.set_a.").returncode == 1
    assert run("wn.set_b.").returncode == 0
    both = run("wn.")
    assert both.returncode == 1 and "FAIL" in both.stdout


def test_without_a_prefix_only_the_family_named_rules_are_gated(tmp_path):
    """`--family whisper` keeps meaning the baseline rows; the `wn.` groups need their prefix."""
    done = _run(tmp_path, _scores(wer=0.2), _prefixed_rules(), "whisper")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("| wer |") == 1


def test_a_prefix_that_selects_nothing_is_an_input_error(tmp_path):
    done = _run(tmp_path, _scores(wer=0.2), _prefixed_rules(), "whisper", prefix="wn.set_c.")
    assert done.returncode == 2


def test_missing_baseline_file_is_an_input_error(tmp_path):
    rules = _rules(
        tmp_path / "nope.json",
        **{"whisper.wer": {"direction": "lower_is_better", "max_delta_abs": 0.003}},
    )
    assert _run(tmp_path, _scores(wer=0.1), rules, "whisper").returncode == 2


def test_committed_thresholds_are_loadable_by_the_gate(tmp_path):
    values = {"der_collar_0.25": 0.1, "jer": 0.1}
    base = _write(tmp_path / "b.json", _scores(**values))
    doc = json.loads(_THRESHOLDS_FILE.read_text())
    diar = {}
    for key, rule in doc["metrics"].items():
        if rule["family"] == "diar":
            diar[key] = {**rule, "baseline": f"{base}#{rule['metric']}"}
    done = _run(tmp_path, _scores(**values), {**doc, "metrics": diar}, "diar")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "der_collar_0.25" in done.stdout


@pytest.fixture(scope="module")
def gate_inputs():
    from tests.integration import diar_gate_inputs

    return diar_gate_inputs


def test_diar_gate_reference_points_at_the_rttm_and_the_scored_region(gate_inputs):
    doc = gate_inputs.reference_doc("karpathy_10m", "karpathy", "/ref/reference.rttm", 600.0)
    assert doc == {
        "schema": "ot-parity-ref/v1",
        "recording_id": "karpathy_10m",
        "corpus": "karpathy",
        "words": [],
        "turns_rttm": "/ref/reference.rttm",
        "scored_region": [0.0, 600.0],
    }


def test_diar_gate_rebases_only_the_diar_baselines(gate_inputs):
    thresholds = json.loads(_THRESHOLDS_FILE.read_text())
    rebased = gate_inputs.rebase_thresholds(thresholds, "/x/smoke.json")
    diar = {k: r for k, r in rebased["metrics"].items() if r["family"] == "diar"}
    baselined = {k: r for k, r in diar.items() if "baseline" in thresholds["metrics"][k]}
    # Absolute-bound diar rules (the vendor-turn rows) have no baseline to rebase.
    bounded = {k: r for k, r in diar.items() if k not in baselined}
    others = {k: r for k, r in rebased["metrics"].items() if r["family"] != "diar"}
    assert {r["baseline"] for r in baselined.values()} == {
        "/x/smoke.json#der_collar_0.25",
        "/x/smoke.json#jer",
    }
    assert bounded == {k: thresholds["metrics"][k] for k in bounded}
    assert bounded
    assert others == {k: thresholds["metrics"][k] for k in others}
    assert others


@pytest.mark.parametrize(
    ("family", "metric", "good", "bad"),
    [
        ("fairness", "short_file_ratio", 0.41, 0.13),
        ("lid", "wrong_routes", 0, 1),
        ("rss", "per_job_mb", 299.0, 301.0),
        ("cancel", "latency_s", 1.9, 2.1),
        ("reattach", "ok", 1, 0),
        ("light", "word_start_timed_coverage", 1.0, 0.98),
    ],
)
def test_wave2_gate_keys_pass_inside_the_bound_and_fail_outside_it(
    tmp_path, family, metric, good, bad
):
    thresholds = json.loads(_THRESHOLDS_FILE.read_text())
    rules = [r for r in thresholds["metrics"].values() if r["family"] == family]
    assert [r["metric"] for r in rules] == [metric]
    assert rules[0]["why"], "every Wave 2 key states why its bound is what it is"

    assert _run(tmp_path, _scores(**{metric: good}), thresholds, family).returncode == 0
    assert _run(tmp_path, _scores(**{metric: bad}), thresholds, family).returncode == 1


# --------------------------------------------------------------------------------------------
# The speaker-bank rows: cluster.b3.* (family cluster) and bank.b3.* (family diar)
# --------------------------------------------------------------------------------------------

_REPO = Path(__file__).resolve().parents[3]
_BANK_RESULTS = _REPO / "docs" / "results" / "benchmarks" / "v080" / "bank"
_CLUSTER_BASELINE = _BANK_RESULTS / "scores_cluster_b3_v070_native.json"
_DIAR_BASELINE = _BANK_RESULTS / "scores_diar_b3_v070_native.json"
_CLUSTER_METRICS = (
    "bcubed_precision",
    "bcubed_recall",
    "bcubed_f1",
    "bcubed_precision_speech",
    "bcubed_recall_speech",
    "bcubed_f1_speech",
    "purity",
    "coverage",
    "ari",
)


def _gate_committed_rules(scores: Path, family: str, prefix: str):
    return subprocess.run(
        [
            sys.executable,
            str(_GATE),
            "--scores",
            str(scores),
            "--thresholds",
            str(_THRESHOLDS_FILE),
            "--family",
            family,
            "--key-prefix",
            prefix,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_cluster_rules_gate_the_score_they_are_baselined_on() -> None:
    done = _gate_committed_rules(_CLUSTER_BASELINE, "cluster", "cluster.b3.")
    assert done.returncode == 0, done.stdout + done.stderr
    for metric in _CLUSTER_METRICS:
        assert f"| {metric} |" in done.stdout


@pytest.mark.parametrize("metric", _CLUSTER_METRICS)
def test_cluster_gate_fails_when_any_one_metric_drops(tmp_path: Path, metric: str) -> None:
    doc = json.loads(_CLUSTER_BASELINE.read_text())
    doc["aggregate"][metric]["value"] -= 0.001
    done = _gate_committed_rules(_write(tmp_path / "scores.json", doc), "cluster", "cluster.b3.")
    assert done.returncode == 1, done.stdout + done.stderr
    assert f"| {metric} |" in done.stdout
    assert done.stdout.count("FAIL") == 1


def test_cluster_gate_exits_2_on_a_missing_metric(tmp_path: Path) -> None:
    doc = json.loads(_CLUSTER_BASELINE.read_text())
    del doc["aggregate"]["bcubed_recall_speech"]
    done = _gate_committed_rules(_write(tmp_path / "scores.json", doc), "cluster", "cluster.b3.")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "bcubed_recall_speech" in done.stderr


def test_bank_diar_rules_gate_the_stored_v070_scores() -> None:
    done = _gate_committed_rules(_DIAR_BASELINE, "diar", "bank.b3.")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "| der_collar_0.25 |" in done.stdout
    assert "| jer |" in done.stdout


def test_bank_diar_gate_fails_on_half_a_point_of_der(tmp_path: Path) -> None:
    doc = json.loads(_DIAR_BASELINE.read_text())
    doc["aggregate"]["der_collar_0.25"]["value"] += 0.006
    done = _gate_committed_rules(_write(tmp_path / "scores.json", doc), "diar", "bank.b3.")
    assert done.returncode == 1, done.stdout + done.stderr
