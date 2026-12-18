"""The ladder's commands: plan, a dry run of run, report, and the two precision calls."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import admin
from paper_bench import cli

pytestmark = pytest.mark.unit


def test_the_plan_counts_every_leg_names_the_blocked_and_totals_the_gpu_hours(capsys, tmp_path):
    assert cli.main(["ladder", "plan", "--docs-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "legs 78: runnable 78, done 0, pending 78, not runnable per job 2" in out
    assert "estimated GPU time of the pending legs:" in out
    assert "L-whisper-large-v3-turbo-fp16-cuda" in out and "224x (anchor)" in out
    assert "nemotron-3_5-asr-streaming-0_6b" in out
    assert "pending  L-whisper-tiny-fp16-cuda-fast" in out


def test_the_plan_narrows_by_model_and_precision_and_refuses_an_unknown_model(capsys, tmp_path):
    args = [
        "ladder",
        "plan",
        "--docs-root",
        str(tmp_path),
        "--models",
        "tiny",
        "--precisions",
        "int8",
    ]
    assert cli.main(args) == 0
    assert "legs 2: runnable 2" in capsys.readouterr().out
    assert cli.main(["ladder", "plan", "--models", "no-such-model"]) == 2
    assert "no-such-model" in capsys.readouterr().err


def test_a_speed_table_replaces_the_assumption(capsys, tmp_path):
    table = tmp_path / "speeds.json"
    table.write_text(json.dumps({"tiny": 800.0}))
    args = [
        "ladder",
        "plan",
        "--docs-root",
        str(tmp_path),
        "--models",
        "tiny",
        "--rtfx-table",
        str(table),
    ]
    assert cli.main(args) == 0
    assert "800x (table)" in capsys.readouterr().out


def test_a_dry_run_prints_every_step_of_each_pending_leg_and_runs_nothing(capsys, tmp_path):
    args = [
        "ladder",
        "run",
        "--dry-run",
        "--docs-root",
        str(tmp_path),
        "--models",
        "tiny",
        "--limit",
        "1",
        "--freeze-tag",
        "paper/v080-sut-x",
    ]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "ladder run: 1 of 4 legs to run" in out
    assert "== leg 1/1: L-whisper-tiny-fp16-cuda" in out
    assert "--asr-model tiny" in out and "set-precision --model tiny --precision fp16" in out


def test_a_leg_already_scored_is_not_run_again(capsys, tmp_path):
    leg = tmp_path / "L-whisper-tiny-fp16-cuda"
    sets = {"paper_tonight_ami8": "ami", "paper_tonight_icsi4": "icsi"}
    for set_name, dataset in sets.items():
        for kind in ("asr", "diar_rttm", "diar_words"):
            path = leg / f"scores_L-whisper-tiny-fp16-cuda_{set_name}_{dataset}_{kind}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")
    (leg / "w").mkdir()
    (leg / "w" / "run-0.json").write_text("{}")
    args = [
        "ladder",
        "run",
        "--dry-run",
        "--docs-root",
        str(tmp_path),
        "--models",
        "tiny",
        "--precisions",
        "fp16",
        "--freeze-tag",
        "paper/v080-sut-x",
    ]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "ladder run: 1 of 2 legs to run" in out
    assert "== leg 1/1: L-whisper-tiny-fp16-cuda-fast" in out
    assert "== leg 1/1: L-whisper-tiny-fp16-cuda\n" not in out


def test_the_report_of_an_empty_results_directory_is_refused(capsys, tmp_path):
    assert (
        cli.main(["ladder", "report", "--docs-root", str(tmp_path), "--out", str(tmp_path / "o")])
        == 2
    )
    assert "no finished legs" in capsys.readouterr().err


def test_set_precision_fails_when_the_int8_copy_is_still_being_written(monkeypatch, capsys):
    monkeypatch.setattr(admin, "set_model_precision", lambda model, precision: "exporting")
    code = cli.main(["set-precision", "--model", "tiny", "--precision", "int8"])
    assert code == 1
    assert "download-models.sh --int8" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("served", "pending", "code"),
    [("int8", False, 0), ("fp16", False, 1), ("int8", True, 1)],
)
def test_check_precision_passes_only_when_it_is_in_force(monkeypatch, served, pending, code):
    monkeypatch.setattr(admin, "model_precision", lambda model: (served, pending))
    assert cli.main(["check-precision", "--model", "tiny", "--precision", "int8"]) == code


def test_a_real_run_refuses_to_start_a_stack_when_an_int8_export_is_missing(capsys, tmp_path):
    args = [
        "ladder",
        "run",
        "--docs-root",
        str(tmp_path / "docs"),
        "--models-dir",
        str(tmp_path),
        "--models",
        "tiny",
        "--precisions",
        "int8",
        "--diar-modes",
        "cuda",
    ]
    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert "whisper-tiny" in err and "download-models.sh --int8" in err
    assert not (tmp_path / "docs").exists(), "nothing ran"


def test_a_dry_run_names_the_missing_int8_exports_and_still_prints_the_steps(capsys, tmp_path):
    args = [
        "ladder",
        "run",
        "--dry-run",
        "--docs-root",
        str(tmp_path / "docs"),
        "--models-dir",
        str(tmp_path),
        "--models",
        "tiny",
        "--precisions",
        "int8",
        "--diar-modes",
        "cuda",
        "--freeze-tag",
        "paper/v080-sut-x",
    ]
    assert cli.main(args) == 0
    captured = capsys.readouterr()
    assert "whisper-tiny" in captured.out + captured.err
    assert "== leg 1/1: L-whisper-tiny-int8-cuda" in captured.out
