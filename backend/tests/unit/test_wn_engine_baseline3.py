"""Baseline-3 through the Rust engine (scripts/wn_oracle/run-baseline3-engine.sh, engine_baseline3.py).

The runner must refuse GPU 0 before it starts an engine, and the comparison with v0.7.0 must
count only words both transcripts contain, at the two start tolerances it reports.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_DIR = _REPO / "scripts" / "wn_oracle"
_SCRIPT = _DIR / "run-baseline3-engine.sh"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import engine_baseline3

_ENV = {
    k: v for k, v in os.environ.items() if k not in {"OT_FORBIDDEN_GPUS", "CUDA_VISIBLE_DEVICES"}
}


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        env=_ENV,
        timeout=60,
        check=False,
    )


def test_the_runner_documents_itself() -> None:
    done = _run("--help")
    assert done.returncode == 0
    for flag in (
        "--gpu",
        "--engine-bin",
        "--operator-file",
        "--secret-file",
        "--out",
        "--family",
        "--model",
        "--allow-reroute",
    ):
        assert flag in done.stdout


@pytest.mark.parametrize(
    ("family", "reroute", "enum_family", "enum_policy"),
    [
        ("whisper", False, "ASR_FAMILY_WHISPER", "ON_UNSUPPORTED_FAIL"),
        ("parakeet", False, "ASR_FAMILY_PARAKEET", "ON_UNSUPPORTED_FAIL"),
        ("auto", True, "ASR_FAMILY_AUTO", "ON_UNSUPPORTED_REROUTE"),
    ],
)
def test_the_request_asks_for_the_family_and_reroute_policy_given(
    family: str, reroute: bool, enum_family: str, enum_policy: str
) -> None:
    from app.engine_client._gen import engine_pb2 as pb

    request = engine_baseline3._request(
        frozenset({"jobs.asr", "jobs.assembly", "jobs.diarize"}),
        "/scratch/a.wav",
        family,
        "",
        reroute,
    )
    assert request.asr.family == getattr(pb, enum_family)
    assert request.asr.on_unsupported == getattr(pb, enum_policy)


@pytest.mark.parametrize("gpu", ["0", "0,1", "x", ""])
def test_the_runner_refuses_gpu_zero_and_junk_before_starting_anything(gpu: str) -> None:
    done = _run("--gpu", gpu, "--engine-bin", "/nonexistent", "--out", "unused")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "refused" in done.stderr or "required" in done.stderr


def _w(text: str, start: float) -> dict[str, object]:
    return {"w": text, "start": start, "end": start + 0.2}


def test_start_agreement_counts_shared_words_at_both_tolerances() -> None:
    ours = [_w(" Hello", 1.00), _w(" there,", 1.50), _w(" extra", 2.0), _w(" world", 3.00)]
    theirs = [_w(" hello", 1.01), _w(" There", 1.62), _w(" world.", 3.30)]
    got = engine_baseline3.start_agreement(ours, theirs)
    assert got["words"] == 3
    assert got["within_20ms"] == pytest.approx(1 / 3)
    assert got["within_100ms"] == pytest.approx(1 / 3)
    near = [_w(" hello", 1.08), _w(" there", 1.55), _w(" world", 3.00)]
    got = engine_baseline3.start_agreement(ours, near)
    assert (got["within_20ms"], got["within_100ms"]) == (pytest.approx(1 / 3), 1.0)


def test_start_agreement_of_nothing_shared_is_zero() -> None:
    got = engine_baseline3.start_agreement([_w(" a", 0.0)], [_w(" b", 0.0)])
    assert got == {"words": 0, "within_20ms": 0.0, "within_100ms": 0.0}
