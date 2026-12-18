"""``scripts/bench/engine-asr-runs.py``: the retry and scoring glue of the AMI-dev ASR driver.

The engine run itself needs a GPU, so it is a wave run. What this file pins is the glue that
decides what a measurement says: how a busy engine is retried (bounded, like the product), what a
failed meeting does to the run, which per-job model and reroute flag the request carries, and how
the run record, the scorer's output and the hypothesis words become one summary line.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "bench" / "engine-asr-runs.py"
_spec = importlib.util.spec_from_file_location("engine_asr_runs", _SCRIPT)
assert _spec is not None and _spec.loader is not None
runs = importlib.util.module_from_spec(_spec)
sys.modules["engine_asr_runs"] = runs
_spec.loader.exec_module(runs)


class BusyError(Exception):
    """Stands in for ``EngineBusyError`` (the real one needs the app on the path)."""

    def __init__(self, retry_after_s: float | None = None) -> None:
        super().__init__("busy")
        self.retry_after_s = retry_after_s


FAILS = (ValueError,)
POLICY = runs.RetryPolicy(attempts=5, default_pause_s=30.0, cap_s=120.0)


def _result(model: str = "m", asr_s: float = 3.0) -> SimpleNamespace:
    return SimpleNamespace(
        stage_timings=SimpleNamespace(seconds={"asr": asr_s}),
        provenance=SimpleNamespace(asr_model=model),
    )


# --- the ask: per-job model, no reroute ------------------------------------------------------


def test_ask_carries_the_per_job_model_and_forbids_rerouting() -> None:
    ask = runs.make_ask("whisper-large-v3")
    assert (ask.family, ask.model, ask.allow_reroute) == ("whisper", "whisper-large-v3", False)


def test_the_family_is_the_callers_and_never_reroutes() -> None:
    ask = runs.make_ask(runs.SLOT, "parakeet")
    assert (ask.family, ask.model, ask.allow_reroute) == ("parakeet", "", False)
    assert (
        runs.build_parser()
        .parse_args(
            [
                "run",
                "--grpc",
                "h:1",
                "--secret-file",
                "s",
                "--audio-root",
                "a",
                "--list",
                "l",
                "--models",
                "slot",
                "--out",
                "o",
                "--family",
                "parakeet",
            ]
        )
        .family
        == "parakeet"
    )


def test_the_slot_token_means_the_engines_own_model() -> None:
    assert runs.make_ask(runs.SLOT).model == ""
    assert runs.run_name("") == runs.SLOT == runs.run_name(runs.SLOT)
    assert runs.run_name("whisper-base") == "whisper-base"


# --- the busy pause --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hint", "expected"),
    [(7.0, 7.0), (None, 30.0), (0.0, 30.0), (900.0, 120.0)],
)
def test_busy_pause_uses_the_hint_then_the_default_and_never_exceeds_the_cap(
    hint: float | None, expected: float
) -> None:
    assert runs.busy_pause(hint, POLICY) == expected


# --- submit with bounded retries -------------------------------------------------------------


def test_a_busy_engine_is_retried_after_its_hint_and_then_succeeds() -> None:
    calls: list[str] = []
    sleeps: list[float] = []
    outcomes: list[BusyError | tuple[str, float]] = [
        BusyError(4.0),
        BusyError(None),
        ("res", 12.5),
    ]

    def submit(path: str) -> tuple[str, float]:
        calls.append(path)
        out = outcomes.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out

    got = runs.submit_with_retries(submit, "a.wav", POLICY, BusyError, FAILS, sleeps.append)
    assert (got.result, got.wall_s, got.attempts, got.error) == ("res", 12.5, 3, None)
    assert sleeps == [4.0, 30.0]
    assert calls == ["a.wav"] * 3


def test_busy_retries_stop_at_the_attempt_limit_and_report_the_last_refusal() -> None:
    sleeps: list[float] = []

    def submit(path: str) -> tuple[str, float]:
        raise BusyError(1.0)

    got = runs.submit_with_retries(submit, "a.wav", POLICY, BusyError, FAILS, sleeps.append)
    assert got.result is None
    assert got.attempts == 5
    assert isinstance(got.error, BusyError)
    assert sleeps == [1.0] * 4  # no pause after the last refusal


def test_an_error_outside_the_recorded_types_propagates() -> None:
    def submit(path: str) -> tuple[str, float]:
        raise KeyError("a bug in the run, not an engine failure")

    with pytest.raises(KeyError):
        runs.submit_with_retries(submit, "a.wav", POLICY, BusyError, FAILS, lambda s: None)


def test_a_recorded_error_is_not_retried() -> None:
    sleeps: list[float] = []

    def submit(path: str) -> tuple[str, float]:
        raise ValueError("bad media")

    got = runs.submit_with_retries(submit, "a.wav", POLICY, BusyError, FAILS, sleeps.append)
    assert got.attempts == 1
    assert isinstance(got.error, ValueError)
    assert sleeps == []


# --- the meeting list ------------------------------------------------------------------------


def test_meeting_list_skips_blank_lines_and_reads_id_and_duration() -> None:
    assert runs.parse_meetings("ES2011a\t1800.5\n\n  \nIS1008b\t900\n") == [
        ("ES2011a", 1800.5),
        ("IS1008b", 900.0),
    ]


def test_meeting_list_rejects_a_line_without_a_duration() -> None:
    with pytest.raises(ValueError, match="line 2"):
        runs.parse_meetings("ES2011a\t1800\nIS1008b\n")


# --- the run loop ----------------------------------------------------------------------------


def _drive(
    tmp_path: Path,
    submit: Callable[[str], tuple[Any, float]],
    only: frozenset[str] = frozenset(),
    sleeps: list[float] | None = None,
) -> dict[str, Any]:
    rows: dict[str, Any] = runs.run_meetings(
        [("A", 100.0), ("B", 50.0)],
        out=tmp_path,
        audio_path=lambda rid: f"/audio/{rid}.wav",
        submit=submit,
        write_hyp=lambda rid, result: {"words": [{"w": "x"}]},
        policy=POLICY,
        busy_type=BusyError,
        fail_types=FAILS,
        sleep=(sleeps if sleeps is not None else []).append,
        only=only,
    )
    return rows


def test_run_records_each_meeting_and_writes_its_hypothesis(tmp_path: Path) -> None:
    rows = _drive(tmp_path, lambda p: (_result("whisper-base", 4.0), 9.0))
    assert rows["A"] == {
        "duration_s": 100.0,
        "wall_s": 9.0,
        "stage_s": {"asr": 4.0},
        "asr_model": "whisper-base",
    }
    assert rows["_attempts"] == {"A": 1, "B": 1}
    assert "_failed" not in rows
    assert json.loads((tmp_path / "hyp" / "A.json").read_text()) == {"words": [{"w": "x"}]}


def test_a_failed_meeting_is_recorded_and_the_run_goes_on(tmp_path: Path) -> None:
    def submit(path: str):
        if path.endswith("A.wav"):
            raise ValueError("bad media")
        return _result(), 2.0

    rows = _drive(tmp_path, submit)
    assert "ValueError" in rows["_failed"]["A"]
    assert "A" not in rows and "B" in rows
    assert not (tmp_path / "hyp" / "A.json").exists()


def test_a_meeting_that_stays_busy_is_failed_after_the_attempt_limit(tmp_path: Path) -> None:
    sleeps: list[float] = []

    def submit(path: str):
        raise BusyError(2.0)

    rows = _drive(tmp_path, submit, sleeps=sleeps)
    assert rows["_attempts"] == {"A": 5, "B": 5}
    assert set(rows["_failed"]) == {"A", "B"}
    assert len(sleeps) == 8


def test_only_restricts_the_meetings(tmp_path: Path) -> None:
    rows = _drive(tmp_path, lambda p: (_result(), 1.0), only=frozenset({"B"}))
    assert "B" in rows and "A" not in rows


# --- scoring glue ----------------------------------------------------------------------------


def test_words_timed_counts_only_words_with_a_start_and_an_end_in_order(tmp_path: Path) -> None:
    (tmp_path / "A.json").write_text(
        json.dumps(
            {
                "words": [
                    {"w": "ok", "start": 0.0, "end": 0.5},
                    {"w": "zero-length", "start": 1.0, "end": 1.0},
                    {"w": "backwards", "start": 2.0, "end": 1.9},
                    {"w": "no-end", "start": 3.0},
                    {"w": "null", "start": None, "end": None},
                ]
            }
        )
    )
    (tmp_path / "B.json").write_text(json.dumps({"words": [{"w": "b", "start": 1, "end": 2}]}))
    assert runs.count_words(tmp_path) == (6, 3)


def test_score_command_asks_for_the_whisper_normaliser_and_the_subset(tmp_path: Path) -> None:
    cmd = runs.score_command(tmp_path / "run", Path("/refs"), ["ES2011a", "IS1008b"], "py")
    assert cmd[0] == "py"
    assert cmd[1].endswith("scripts/bench/score_asr_parity.py")
    flags = dict(zip(cmd[2::2], cmd[3::2], strict=False))
    assert flags["--normalizer"] == "whisper"
    assert flags["--hyp"] == str(tmp_path / "run" / "hyp")
    assert flags["--ref"] == "/refs"
    assert flags["--out"].endswith("asr-sub.json")
    assert cmd[cmd.index("--recordings") + 1 :] == ["ES2011a,IS1008b"]  # one comma-separated value
    full = runs.score_command(tmp_path / "run", Path("/refs"), [], "py")
    assert "--recordings" not in full
    assert dict(zip(full[2::2], full[3::2], strict=False))["--out"].endswith("/asr.json")


def _score_doc(**values: float) -> dict:
    return {"aggregate": {k: {"value": v} for k, v in values.items()}}


def test_summary_reproduces_the_hand_scored_line(tmp_path: Path) -> None:
    run = {
        "A": {"duration_s": 100.0, "wall_s": 10.0, "stage_s": {"asr": 6.0}, "asr_model": "m"},
        "B": {"duration_s": 300.0, "wall_s": 10.0, "stage_s": {"asr": 2.5}, "asr_model": "m"},
        "_attempts": {"A": 1, "B": 3},
        "_failed": {"C": "boom"},
        "_peak_vram_mib": 4321,
    }
    got = runs.summarise(
        "whisper-base",
        run,
        _score_doc(
            wer=0.2, wer_whisper=0.1, pct_start_within_100ms=0.5, word_start_timed_coverage=1.0
        ),
        (10, 9),
    )
    assert got["run"] == "whisper-base"
    assert got["n_files"] == 2
    assert got["failed"] == {"C": "boom"}
    assert (got["wer"], got["wer_whisper"], got["within100"]) == (0.2, 0.1, 0.5)
    assert got["within200"] is None  # a metric the scorer did not write is null, not 0
    assert (got["hyp_words"], got["hyp_words_timed"]) == (10, 9)
    assert got["rtfx_total"] == 20.0  # 400 audio seconds over 20 wall seconds
    assert got["asr_s"] == 8.5
    assert got["busy_retries"] == 2
    assert got["peak_vram_mib"] == 4321
    assert got["model"] == ["m"]


def test_summary_of_a_run_with_no_finished_meeting_has_no_rtf() -> None:
    got = runs.summarise("x", {"_failed": {"A": "e"}, "_peak_vram_mib": 0}, _score_doc(), (0, 0))
    assert got["n_files"] == 0
    assert got["rtfx_total"] is None
    assert got["model"] == []
