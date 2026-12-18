"""The model ladder report: VRAM classes, the Pareto front, the best model per card, rendering."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import ladder_analysis as la
from paper_bench import ladder_figures
from paper_bench import ladder_report
from paper_bench import ladder_results

pytestmark = pytest.mark.unit


def row(leg, wer, rtfx, vram, der=0.2, model=None, precision="fp16"):
    return la.Row(
        leg=leg,
        model=model or leg,
        family="whisper",
        precision=precision,
        diar_mode="cuda",
        wer=wer,
        der=der,
        jer=0.3,
        rtfx=rtfx,
        peak_vram_mib=vram,
        n_recordings=12,
        audio_h=7.88,
    )


# ---- VRAM classes ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("peak_mib", "label"),
    [
        (1, "4"),
        (4096, "4"),
        (4097, "6"),
        (6144, "6"),
        (6145, "8"),
        (8192, "8"),
        (8193, "12"),
        (12288, "12"),
        (12289, "24+"),
        (60000, "24+"),
    ],
)
def test_a_model_lands_in_the_smallest_class_that_holds_its_measured_peak(peak_mib, label):
    assert la.vram_class(peak_mib) == label


def test_a_model_with_no_measured_peak_has_no_class():
    assert la.vram_class(None) is None


def test_grouping_is_exclusive_and_keeps_the_unmeasured_apart():
    rows = [row("a", 0.1, 100, 3000), row("b", 0.1, 100, 4500), row("c", 0.1, 100, None)]
    grouped = la.group_by_class(rows)
    assert [r.leg for r in grouped.classes["4"]] == ["a"]
    assert [r.leg for r in grouped.classes["6"]] == ["b"]
    assert grouped.classes["8"] == [] and grouped.classes["24+"] == []
    assert [r.leg for r in grouped.unmeasured] == ["c"]
    assert list(grouped.classes) == ["4", "6", "8", "12", "24+"]


# ---- Pareto front ----------------------------------------------------------------------------


def test_the_pareto_front_keeps_what_nothing_beats_on_both_speed_and_error():
    rows = [
        row("slow-best", 0.10, 50, 1),
        row("fast-worst", 0.30, 400, 1),
        row("middle", 0.15, 200, 1),
        row("dominated", 0.20, 100, 1),  # middle is faster and more accurate
        row("also-dominated", 0.12, 40, 1),  # slow-best is faster and more accurate
    ]
    front = la.pareto_front(rows, la.WER)
    assert [r.leg for r in front] == ["slow-best", "middle", "fast-worst"]


def test_two_identical_points_both_stay_on_the_front():
    rows = [row("x", 0.1, 100, 1), row("y", 0.1, 100, 1)]
    assert {r.leg for r in la.pareto_front(rows, la.WER)} == {"x", "y"}


def test_a_row_without_the_metric_is_never_on_the_front():
    rows = [row("a", 0.1, 100, 1, der=None), row("b", 0.2, 50, 1, der=0.3)]
    assert [r.leg for r in la.pareto_front(rows, la.DER)] == ["b"]


def test_the_front_of_der_can_differ_from_the_front_of_wer():
    rows = [row("a", 0.10, 100, 1, der=0.30), row("b", 0.20, 100, 1, der=0.10)]
    assert [r.leg for r in la.pareto_front(rows, la.WER)] == ["a"]
    assert [r.leg for r in la.pareto_front(rows, la.DER)] == ["b"]


# ---- best per class --------------------------------------------------------------------------


def test_each_card_size_offers_everything_that_fits_it_not_just_its_own_bucket():
    rows = [row("tiny", 0.30, 500, 2000), row("big", 0.10, 60, 7000)]
    best = {b.card: b for b in la.best_per_class(rows)}
    assert best["4"].most_accurate.leg == "tiny"
    assert best["6"].most_accurate.leg == "tiny"
    assert best["8"].most_accurate.leg == "big"
    assert best["24+"].most_accurate.leg == "big"
    assert best["8"].candidates == 2 and best["4"].candidates == 1


def test_the_fastest_within_one_wer_point_of_the_best_is_chosen_and_the_edge_is_inclusive():
    rows = [
        row("best", 0.100, 50, 9000),
        row("edge", 0.110, 120, 9000),  # exactly one point worse: allowed
        row("over", 0.1101, 900, 9000),  # just past one point: not allowed
        row("quick-ok", 0.105, 100, 9000),
    ]
    best = {b.card: b for b in la.best_per_class(rows)}["12"]
    assert best.most_accurate.leg == "best"
    assert best.fastest_near_best.leg == "edge"


def test_the_most_accurate_ties_go_to_the_faster_and_the_fastest_may_be_the_best_itself():
    rows = [row("a", 0.1, 50, 1000), row("b", 0.1, 80, 1000)]
    best = la.best_per_class(rows)[0]
    assert best.most_accurate.leg == "b" and best.fastest_near_best.leg == "b"


def test_a_class_nothing_fits_has_no_answer_and_unmeasured_rows_do_not_count():
    rows = [row("big", 0.1, 50, 20000), row("unknown", 0.05, 500, None)]
    by_card = {b.card: b for b in la.best_per_class(rows)}
    assert by_card["4"].most_accurate is None and by_card["4"].candidates == 0
    assert by_card["24+"].most_accurate.leg == "big"


def test_a_row_with_no_wer_cannot_be_the_most_accurate():
    rows = [row("nower", None, 500, 1000), row("ok", 0.2, 10, 1000)]
    assert la.best_per_class(rows)[0].most_accurate.leg == "ok"


def test_the_ranks_order_by_error_then_speed_and_by_speed_then_error():
    rows = [row("a", 0.2, 100, 1), row("b", 0.1, 50, 1), row("c", 0.1, 80, 1), row("d", None, 9, 1)]
    assert [r.leg for r in la.rank_by_accuracy(rows)] == ["c", "b", "a", "d"]
    assert [r.leg for r in la.rank_by_speed(rows)] == ["a", "c", "b", "d"]


# ---- results from files ----------------------------------------------------------------------


def _score(path: Path, metric: str, per_recording: Mapping[str, tuple[float, float]]):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "ot-parity-score/v1",
                "recordings": {
                    rid: {metric: {"value": errors / n, "n": n}}
                    for rid, (errors, n) in per_recording.items()
                },
            }
        )
    )


def _run_file(path: Path, leg: str, model: str, precision: str, files):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "ot-paper-run/v1",
                "leg": leg,
                "window_id": "w1",
                "pass": {"index": 0, "kind": "accuracy", "start_utc": "a", "end_utc": "b"},
                "system": {
                    "id": leg,
                    "code_commit": "abcdef0123",
                    "models": [{"catalog_id": model, "family": "whisper", "runtime": "native"}],
                    "precision": {"asr": precision, "diar_mode": "cuda"},
                },
                "identity": {"commit": "abcdef0123", "gpu": {"index": 1}},
                "gpu": {"index": 1, "pci_bus_id": "x", "emulated": False},
                "files": files,
                "raw": {"dir": "/r"},
            }
        )
    )


def _file(rid, duration, wall, vram, status="completed"):
    return {
        "recording_id": rid,
        "duration_s": duration,
        "status": status,
        "wall_s": wall,
        "peak_vram_process_mib": vram,
    }


@pytest.fixture
def results_root(tmp_path):
    leg = "L-whisper-tiny-fp16-cuda"
    d = tmp_path / leg
    for dataset, rids in (("ami", {"r1": (10, 100), "r2": (30, 300)}), ("icsi", {"r3": (0, 100)})):
        _score(d / f"scores_{leg}_paper_tonight_{dataset}_{dataset}_asr.json", "wer", rids)
        _score(
            d / f"scores_{leg}_paper_tonight_{dataset}_{dataset}_diar_words.json",
            "der_collar_0.25",
            {k: (v[0] / 2, v[1]) for k, v in rids.items()},
        )
    _run_file(
        d / "w1" / "run-0.json",
        leg,
        "tiny",
        "fp16",
        [
            _file("r1", 100, 1, 2500),
            _file("r2", 300, 3, 3100),
            _file("r3", 100, 1, 2800),
            _file("r4", 100, 99, 9999, status="error"),
        ],
    )
    return tmp_path


def test_the_rows_pool_errors_over_words_not_the_mean_of_rates(results_root):
    [r] = ladder_results.collect_rows(results_root)
    assert r.wer == pytest.approx(40 / 500)  # not (0.1 + 0.1 + 0.0) / 3
    assert r.der == pytest.approx(20 / 500)
    assert (r.model, r.precision, r.diar_mode, r.n_recordings) == ("tiny", "fp16", "cuda", 3)


def test_speed_is_audio_over_wall_of_completed_files_and_vram_is_the_highest_peak(results_root):
    [r] = ladder_results.collect_rows(results_root)
    assert r.rtfx == pytest.approx(500 / 5)  # the failed file counts for nothing
    assert r.peak_vram_mib == 3100
    assert r.audio_h == pytest.approx(500 / 3600)


def test_a_leg_with_scores_but_no_run_file_is_not_a_finished_leg(results_root):
    next((results_root / "L-whisper-tiny-fp16-cuda").rglob("run-0.json")).unlink()
    assert ladder_results.collect_rows(results_root) == []


def test_a_directory_that_is_not_a_ladder_leg_is_ignored(results_root):
    (results_root / "A-C").mkdir()
    (results_root / "A-C" / "run-0.json").write_text("{}")
    assert len(ladder_results.collect_rows(results_root)) == 1


# ---- rendering -------------------------------------------------------------------------------


def _rows():
    return [
        row("tiny", 0.30, 500, 2000, model="tiny"),
        row("big", 0.10, 60, 7000, model="large-v3"),
        row("mid", 0.105, 150, 5000, model="small", precision="int8"),
    ]


def test_the_figure_is_drawn_once_per_theme_and_the_two_differ():
    light = ladder_figures.scatter_svg(_rows(), la.WER, "light")
    dark = ladder_figures.scatter_svg(_rows(), la.WER, "dark")
    assert light.lstrip().startswith("<?xml") and "<svg" in light
    assert light != dark
    assert "large-v3" in light


def test_a_figure_with_no_data_is_none_not_an_empty_picture():
    assert ladder_figures.scatter_svg([], la.WER, "light") is None
    assert ladder_figures.scatter_svg([row("a", 0.1, 10, 1, der=None)], la.DER, "light") is None


def test_the_report_labels_its_data_and_names_every_class_and_the_pareto_members():
    report = ladder_report.build(_rows(), hardware="RTX 3080 Ti 12 GB")
    md = ladder_report.render_markdown(report)
    assert "AMI" in md and "ICSI" in md and "licensed" in md
    for label in ("4 GB", "6 GB", "8 GB", "12 GB", "24+ GB"):
        assert label in md
    assert "Pareto" in md and "large-v3" in md
    assert "![" in md and "speed_vs_wer.light.svg" in md


def test_the_html_is_self_contained_and_follows_the_readers_light_or_dark_setting():
    html = ladder_report.render_html(ladder_report.build(_rows(), hardware="x"))
    assert "prefers-color-scheme" in html
    assert 'media="(prefers-color-scheme: dark)"' in html
    assert "<script" not in html and "http://" not in html and "https://" not in html


def test_the_json_carries_every_row_the_classes_and_the_choice_per_card():
    doc = ladder_report.build(_rows(), hardware="x").document
    assert doc["schema"] == "ot-ladder-report/v1"
    assert {r["leg"] for r in doc["rows"]} == {"tiny", "big", "mid"}
    cards = {c["card_gb"]: c for c in doc["fits_on_a_card"]}
    assert cards["8"]["most_accurate"]["leg"] == "big"
    assert cards["8"]["fastest_within_one_wer_point"]["leg"] == "mid"
    assert doc["pareto"]["wer"] == ["big", "mid", "tiny"]


def test_the_written_report_carries_no_local_media_names(tmp_path):
    report = ladder_report.build(_rows(), hardware="x")
    ladder_report.write(report, tmp_path)
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == [
        "ladder.html",
        "ladder.json",
        "ladder.md",
        "speed_vs_der.dark.svg",
        "speed_vs_der.light.svg",
        "speed_vs_wer.dark.svg",
        "speed_vs_wer.light.svg",
    ]
    text = "".join(p.read_text() for p in tmp_path.glob("ladder.*"))
    for local in ("karpathy", "podcast", "joe", "rogan"):
        assert local not in text.lower()
