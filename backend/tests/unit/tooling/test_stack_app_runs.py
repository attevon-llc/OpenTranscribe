"""``scripts/bench/stack-app-runs.py`` and ``scripts/bench/stack_app/``: the pure logic of the stack drivers.

The runs themselves need a stack, a card and the host lock. What decides what a measurement says
is tested here: which words count as timed, how a job's queue wait and real-time factors are
derived, how a batch's throughput is computed, which engine models count as resident, how a stack
is addressed, and the exact simulator and scorer calls.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
sys.path.insert(0, str(_SCRIPTS))
from stack_app import client
from stack_app import metrics
from stack_app import results
from stack_app import t15
from stack_app.target import AppTarget
from stack_app.target import from_stack
from stack_app.target import resolve_target

_spec = importlib.util.spec_from_file_location("stack_app_runs", _SCRIPTS / "stack-app-runs.py")
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
sys.modules["stack_app_runs"] = cli
_spec.loader.exec_module(cli)

TARGET = AppTarget("http://localhost:7074", "http://localhost:7073", "eng", "pg")


# --- words from stored segments ---------------------------------------------------------------


def test_a_word_is_timed_only_with_numeric_start_and_end_in_order() -> None:
    stored = json.dumps(
        [
            {"word": "ok", "start": 0.0, "end": 0.5, "probability": 0.9},
            {"word": "same", "start": 1.0, "end": 1.0},
            {"word": "back", "start": 2.0, "end": 1.9},
            {"word": "open", "start": 3.0},
            {"word": "none", "start": None, "end": None},
        ]
    )
    words, timed = results.words_from_segments([[stored, "0", "4", "ok same back open none"]])
    assert [w["w"] for w in words] == ["ok", "same", "back", "open", "none"]
    assert timed == 2
    assert words[0] == {"w": "ok", "start": 0.0, "end": 0.5, "speaker": None, "p": 0.9}
    assert words[2]["start"] is None and words[2]["end"] is None  # untimed words carry no times


def test_a_segment_without_word_rows_contributes_its_text_untimed() -> None:
    words, timed = results.words_from_segments([["null", "0", "2", "hello there world"]])
    assert [w["w"] for w in words] == ["hello", "there", "world"]
    assert timed == 0
    assert all(w["start"] is None for w in words)


def test_word_text_falls_back_to_text_and_probability_to_score() -> None:
    stored = json.dumps([{"text": "hi", "start": 0, "end": 1, "score": 0.5}])
    words, _ = results.words_from_segments([[stored, "0", "1", "hi"]])
    assert (words[0]["w"], words[0]["p"]) == ("hi", 0.5)


# --- job timings ------------------------------------------------------------------------------

JOB = {
    "upload_time": "2026-12-09T10:00:00+00:00",
    "completed_at": "2026-12-09T10:01:40+00:00",
    "duration": "1000",
}
STAGES = [
    {"stage": "preprocess", "duration_ms": 1000, "started_at": "2026-12-09T10:00:05+00:00"},
    {"stage": "asr", "duration_ms": 50000, "started_at": "2026-12-09T10:00:10+00:00"},
    {"stage": "finalize", "duration_ms": 100, "started_at": None},
]


def test_job_timings_use_the_first_stage_start_and_the_upload_to_done_wall() -> None:
    got = results.derive_times(JOB, STAGES)
    assert got["queue_wait_s"] == 5.0
    assert got["upload_to_done_s"] == 100.0
    assert got["rtfx"] == 10.0  # 1000 s of audio over 100 s
    assert got["asr_rtfx"] == 20.0  # over the 50 s asr stage alone
    assert got["stages_ms"]["asr"] == 50000


def test_a_job_with_no_stage_rows_has_no_queue_wait_or_asr_rtfx() -> None:
    got = results.derive_times(JOB, [])
    assert got["queue_wait_s"] is None and got["asr_rtfx"] is None and got["first_stage"] is None
    assert got["rtfx"] == 10.0


# --- batch background and throughput -----------------------------------------------------------


def _row(i: int) -> dict[str, str]:
    return {
        "dataset": "ami",
        "split": "train",
        "meeting_id": f"M{i:02d}",
        "audio_path": f"a/{i}.wav",
    }


def test_train_selection_is_sorted_offset_and_bounded() -> None:
    rows = [_row(i) for i in (5, 1, 3, 2, 4)] + [
        {"dataset": "ami", "split": "dev", "meeting_id": "A00", "audio_path": "x"},
        {"dataset": "icsi", "split": "train", "meeting_id": "B00", "audio_path": "y"},
    ]
    assert [r["meeting_id"] for r in results.select_train(rows, 2, 1)] == ["M02", "M03"]
    assert [r["meeting_id"] for r in results.select_train(rows, 10, 4)] == ["M05"]
    assert results.select_train(rows, 3, 9) == []


def _db(done: str, status: str = "completed", dur: str = "600") -> list[str]:
    return ["f.wav", dur, "2026-12-09T10:00:00+00:00", "2026-12-09T10:00:02+00:00", done, status]


def test_batch_summary_counts_only_completed_files_in_the_throughput() -> None:
    rows = [
        _db("2026-12-09T10:01:00+00:00"),
        _db("2026-12-09T10:02:00+00:00"),
        ["g.wav", "600", "2026-12-09T10:00:00+00:00", "", "", "error"],
    ]
    got = results.batch_summary("t", rows)
    assert (got["files"], got["completed"], got["statuses"]) == (3, 2, ["completed", "error"])
    assert got["audio_s"] == 1200.0 and got["wall_s"] == 120.0
    assert got["throughput_x_realtime"] == 10.0
    assert got["upload_to_done_s_max"] == 120.0


def test_a_batch_with_nothing_completed_reports_no_throughput() -> None:
    got = results.batch_summary(
        "t", [["f", "1", "2026-12-09T10:00:00+00:00", "", "", "processing"]]
    )
    assert got == {"tag": "t", "files": 1, "completed": 0, "statuses": ["processing"]}


# --- engine metrics ---------------------------------------------------------------------------


def test_resident_models_are_those_with_the_loaded_gauge_at_one() -> None:
    text = "\n".join(
        [
            "# HELP ot_engine_model_loaded x",
            'ot_engine_model_loaded{model="whisper-tiny"} 1',
            'ot_engine_model_loaded{model="parakeet"} 0',
            'ot_engine_model_loaded{model="speakrs"} 1',
            'ot_engine_vram_bytes{kind="pool_reserved"} 2097152',
        ]
    )
    models, vram = metrics.parse_loaded(text)
    assert models == ["speakrs", "whisper-tiny"]
    assert vram == {"pool_reserved": 2}


def test_the_model_list_of_a_healthz_prefers_the_resident_one() -> None:
    assert metrics.resident({"loaded_models": ["a"], "resident_models": ["b"]}) == ["b"]
    assert metrics.resident({"loaded_models": ["a"]}) == ["a"]
    assert metrics.resident({"x": 1}) is None


# --- stack addressing -------------------------------------------------------------------------


def test_a_target_is_built_from_the_ports_the_stack_publishes() -> None:
    t = from_stack({"BACKEND_PORT": 7074, "FRONTEND_PORT": 7073}, "e", "p")
    assert (t.api_url, t.ui_url) == ("http://localhost:7074", "http://localhost:7073")
    assert (t.engine_container, t.postgres_container) == ("e", "p")


def test_a_stack_missing_a_port_or_container_is_refused() -> None:
    with pytest.raises(SystemExit, match="BACKEND_PORT"):
        from_stack({"FRONTEND_PORT": 1}, "e", "p")
    with pytest.raises(SystemExit):
        from_stack({"BACKEND_PORT": 1, "FRONTEND_PORT": 2}, "", "p")


def _args(**kw: str | None) -> argparse.Namespace:
    base = {
        "fresh": None,
        "project": None,
        "api_url": None,
        "ui_url": None,
        "engine_container": None,
        "postgres_container": None,
    }
    return argparse.Namespace(**{**base, **kw})


def test_four_overrides_need_no_stack_and_an_unnamed_stack_is_refused() -> None:
    got = resolve_target(
        _args(api_url="a", ui_url="u", engine_container="e", postgres_container="p")
    )
    assert got == AppTarget("a", "u", "e", "p")
    with pytest.raises(SystemExit, match="name the stack"):
        resolve_target(_args())


# --- calls and files --------------------------------------------------------------------------


def test_the_cookie_line_carries_both_tokens() -> None:
    assert client.cookie_header("tok", "csrf") == "access_token=tok; csrf_token=csrf"


def test_the_simulator_runs_through_the_ui_port_with_the_given_engine() -> None:
    cmd = t15.sim_command(
        Path("/bin/sim"),
        Path("c.json"),
        Path("/data"),
        TARGET,
        Path("ck"),
        "parakeet",
        3,
        120,
        Path("o.jsonl"),
    )
    flags = dict(zip(cmd[2::2], cmd[3::2], strict=False))
    assert cmd[:2] == ["/bin/sim", "run"]
    assert (
        flags["--api-url"] == "http://localhost:7073"
    )  # the UI proxies /engine; the API answers 403
    assert (flags["--engines"], flags["--sessions"], flags["--max-seconds"]) == (
        "parakeet",
        "3",
        "120",
    )
    assert flags["--mint"] == "api" and flags["--seed"] == "1" and flags["--stagger-s"] == "5"


def test_the_scorer_call_names_the_event_log_and_hypothesis_dir() -> None:
    cmd = t15.score_command(Path("r.jsonl"), Path("l.json"), Path("hyp"), "py")
    assert cmd[0] == "py" and cmd[1].endswith("scripts/bench/score_live_latency.py")
    assert cmd[2:] == ["--run", "r.jsonl", "--out", "l.json", "--hyp-dir", "hyp"]


def test_parser_requires_a_stack_independent_set_of_flags_and_lists_every_subcommand() -> None:
    ap = cli.build_parser()
    got = ap.parse_args(
        [
            "upload",
            "--fresh",
            "gs",
            "--speech-root",
            "/d",
            "--out",
            "o",
            "--label",
            "l",
            "--model",
            "large-v3",
            "ES2011b",
            "IS1008b",
        ]
    )
    assert (got.model, got.meetings, got.gpu, got.fresh) == (
        "large-v3",
        ["ES2011b", "IS1008b"],
        1,
        "gs",
    )
    with pytest.raises(SystemExit):
        ap.parse_args(
            [
                "t15",
                "--fresh",
                "gs",
                "--out",
                "o",
                "--speech-root",
                "/d",
                "--mode",
                "X",
                "--tag",
                "t",
                "--sim-bin",
                "s",
                "--corpus",
                "c",
            ]
        )
    with pytest.raises(SystemExit):
        cli.main(["--help"])
