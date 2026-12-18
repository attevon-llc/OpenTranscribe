"""Cold start, components, determinism and the shared 8 GB check as legs of the driver."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from paper_bench import cli
from paper_bench import coldstart
from paper_bench import legs
from paper_bench import programme_legs
from paper_bench import run
from paper_bench import schedule
from paper_bench.steps import StepError

pytestmark = pytest.mark.unit


def _leg(leg_id: str, **over) -> str:
    lines: list[str] = []
    opts = run.Options(dry_run=True, window_id="d", **over)
    assert legs.dispatch(leg_id, opts, lines.append) == 0
    return "\n".join(lines).replace("'", "")


def test_every_leg_id_the_runbook_names_is_dispatchable():
    ids = set(legs.dry_run_legs())
    assert {"A-C", "A-B", "A-A", "A-Bfp16", "A-pk", "T-C", "T-C-pk", "L-live", "L-load"} <= ids
    assert {"L-playback", "C-A", "C-B", "C-C", "M-1", "M-2-12g", "M-2-8g", "K-C", "K-B"} <= ids
    assert {"U", "B-1"} <= ids
    assert legs.dispatch("nope", run.Options(dry_run=True, window_id="d"), lambda _l: None) == 2


def test_the_engine_cold_start_alternates_warm_and_emptied_kernel_caches_with_a_first_transcript():
    text = _leg("K-C")
    rounds = [line for line in text.splitlines() if "paper_benchmark.py cold-start engine" in line]
    assert len(rounds) == 10
    assert [("--wipe-kernel-cache" in r) for r in rounds] == [False, True] * 5
    assert text.count("benchmark_parallel.py") == 10 and "--sequential" in text
    assert text.count("[python] first-corpus-") == 10 and "[python] cold-summary" in text
    assert "--container {engine_container}" in text and "/engine/models" in text


def test_the_v070_cold_start_restarts_only_the_gpu_worker_of_its_own_stack():
    text = _leg("K-B")
    rounds = [line for line in text.splitlines() if "cold-start worker" in line]
    assert len(rounds) == 5 and all("--fresh ppb" in r for r in rounds)
    assert "wipe-kernel-cache" not in text and "paper-v070" in text


def test_the_worker_restart_command_uses_flags_opentr_knows():
    cmd = coldstart.worker_restart_command("ppb")
    text = (_SCRIPTS.parents[1] / "opentr.sh").read_text() + (
        _SCRIPTS.parent / "lib" / "restart-services.sh"
    ).read_text()
    assert cmd[0] == "./opentr.sh" and cmd[1] == "restart-backend"
    assert all(flag in text for flag in cmd if flag.startswith("--"))
    assert "celery-worker" in text


def test_components_need_the_wn_environment_and_run_the_sweep_then_the_speakrs_spike(monkeypatch):
    text = _leg("U")
    assert text.index("run-pipeline-leg.sh") < text.index("spike-speakrs-diarize")
    assert "--with-sweep --sets ami-test16" in text and "opentr.sh start" not in text
    assert "CUDA_VISIBLE_DEVICES=1" in text
    step = programme_legs._need_env(("WN_MODELS_DIR_ABSENT_FOR_TEST",))
    monkeypatch.delenv("WN_MODELS_DIR_ABSENT_FOR_TEST", raising=False)
    with pytest.raises(StepError, match="WN_MODELS_DIR_ABSENT_FOR_TEST"):
        step.call({})
    monkeypatch.setenv("WN_MODELS_DIR_ABSENT_FOR_TEST", "x")
    step.call({})


def test_determinism_runs_the_cuda_lane_at_groups_1_and_8_and_asks_for_its_inputs():
    text = _leg("B-1", det_model=Path("/m"), det_windows=Path("/w"), det_recording="IS1009a")
    assert "ot-whisper-bench determinism --device cuda --model /m --windows /w" in text
    assert "--groups 1,8 --beam 1,5" in text and "opentr.sh start" not in text
    with pytest.raises(StepError, match="--det-model"):
        programme_legs._need_inputs(run.Options(dry_run=False, window_id="x"))


def test_the_shared_eight_gb_check_runs_solo_and_at_four_under_the_cap_with_shared_rules():
    text = _leg("M-1")
    assert "OT_ENGINE__GPU__VRAM_BUDGET_MB=7812" in text and "--batches 4" in text
    assert "/M-1/" in text
    assert schedule.EXTRA_LEGS["M-1"][1].shared and schedule.EXTRA_LEGS["B-1"][1].shared


def test_cold_start_summary_gives_medians_per_kernel_cache_state_and_reads_the_wall(tmp_path):
    rounds = [
        {"kernel_cache": "warm", "ready_s": 10.0, "first_transcript_s": 20.0},
        {"kernel_cache": "warm", "ready_s": 14.0, "first_transcript_s": 22.0},
        {"kernel_cache": "cold", "ready_s": 40.0, "first_transcript_s": None},
    ]
    doc = coldstart.summarize(rounds)
    assert doc["groups"]["warm"]["ready_s_median"] == 12.0
    assert doc["groups"]["warm"]["first_transcript_s_median"] == 21.0
    assert doc["groups"]["cold"]["first_transcript_s_median"] is None
    metrics = tmp_path / "metrics.json"
    metrics.write_text(json.dumps({"files": [{"status": "completed", "wall_elapsed_s": 17.5}]}))
    assert coldstart.read_first_transcript_s(metrics) == 17.5
    metrics.write_text(json.dumps({"files": [{"status": "error", "wall_elapsed_s": 1.0}]}))
    assert coldstart.read_first_transcript_s(metrics) is None


def test_an_engine_round_stops_before_it_empties_the_caches_and_times_until_healthy(tmp_path):
    models = tmp_path / "models"
    (models / "cuda-cache").mkdir(parents=True)
    (models / "cuda-cache" / "k.bin").write_text("kernel")
    (models / "weights.bin").write_text("w")
    calls: list[list[str]] = []
    health = iter(["false ", "true starting", "true healthy"])

    def fake_run(cmd, **_):
        calls.append(cmd[1:3])
        if cmd[1] == "inspect":
            return SimpleNamespace(stdout=next(health))
        return SimpleNamespace(stdout="")

    ticks = iter(range(0, 100, 5))
    doc = coldstart.engine_round(
        "eng",
        models,
        wipe_kernels=True,
        run=fake_run,
        clock=lambda: float(next(ticks)),
        sleep=lambda _s: None,
    )
    assert [c[0] for c in calls if c[0] != "inspect"] == ["stop", "start"]
    assert doc["kernel_cache"] == "cold" and doc["files_evicted"] == 1 and doc["ready_s"] > 0
    assert (models / "cuda-cache").is_dir() and not any((models / "cuda-cache").iterdir())
    assert (models / "weights.bin").read_text() == "w"


def test_page_cache_eviction_visits_every_file_and_leaves_them_intact(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).write_bytes(os.urandom(4096))
    assert coldstart.evict_page_cache(tmp_path) == 2
    assert (tmp_path / "a").stat().st_size == 4096


def test_the_worker_round_needs_its_stack_name_and_directory(capsys):
    args = [
        "cold-start",
        "worker",
        "--container",
        "c",
        "--models-dir",
        "/m",
        "--out",
        "x.json",
    ]
    assert cli.main(args) == cli.EXIT_USAGE
    assert "--fresh and --cwd" in capsys.readouterr().err


def test_windows_six_and_thirteen_list_through_the_cli(capsys):
    assert cli.main(["window", "--window", "W6", "--dry-run"]) == 0
    assert cli.main(["window", "--window", "W13", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.count("cold-start") >= 10 and "run-pipeline-leg.sh" in out and "SKIP" not in out


_CORPUS = Path(__file__).resolve().parents[4] / "docs" / "results" / "benchmark-corpus"
_CLEARED_DATASETS = frozenset({"ami", "icsi"})


def _datasets_of(set_name):
    files = json.loads((_CORPUS / f"{set_name}.json").read_text())["files"]
    return {f["dataset"] for f in files}


def test_every_default_accuracy_set_holds_only_licence_cleared_recordings():
    from paper_bench.systems import ACCURACY_LEGS
    from paper_bench.systems import ACCURACY_SETS

    named = {*ACCURACY_SETS, *(s for leg in ACCURACY_LEGS.values() for s in leg.sets)}
    assert named
    for set_name in named:
        assert _datasets_of(set_name) <= _CLEARED_DATASETS, set_name


def test_the_timing_sets_hold_only_licence_cleared_recordings():
    for set_name in ("paper_timing_t3", "paper_timing_t8"):
        assert _datasets_of(set_name) <= _CLEARED_DATASETS, set_name
