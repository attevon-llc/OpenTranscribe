"""``./opentr.sh bench parity`` runs export -> score -> gate, in that order, and starts no stack.

Static text scans of ``opentr.sh`` and ``scripts/lib/bench-parity.sh`` (the style of
``test_opentr_bench_gates.py``), plus the argument handling run for real: it needs no Docker, GPU
or stack, and the arm rejects bad input before any script it calls is reached.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._opentr_source import opentr_text

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_OPENTR = _REPO / "opentr.sh"
_LIB = _REPO / "scripts" / "lib" / "bench-parity.sh"


def _arm() -> str:
    """The body of the ``parity)`` arm of the bench case; raises when it is missing."""
    source = opentr_text()
    start = source.index("      parity)\n")
    end = source.index("      rag)\n", start)
    return source[start:end]


def test_the_arm_exists_and_delegates_to_the_library():
    arm = _arm()

    assert "bench_parity " in arm
    assert "source ./scripts/lib/bench-parity.sh" in opentr_text()


def test_the_three_scripts_run_in_order():
    body = _LIB.read_text()
    positions = [
        body.index("scripts/bench/export_hypotheses.py"),
        body.index('"$py" "$scorer"'),
        body.index("scripts/bench/parity_gate.py"),
    ]

    assert positions == sorted(positions)
    assert "scripts/bench/score_diar_parity.py" in body
    assert "scripts/bench/score_asr_parity.py" in body
    assert "scripts/bench/engine_metrics_snapshot.py" in body


def test_it_starts_no_stack():
    body = _LIB.read_text() + _arm()

    assert not re.search(r"docker compose|compose up|\bstart\b dev|bench_stack_env\s*$", body)
    assert "nvidia-smi" not in body
    assert "docker exec" in body  # only to scrape the engine, never to start anything


def test_bench_help_and_top_level_help_list_it():
    source = opentr_text()

    assert source.count("bench parity --set S --family F") == 2


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--set", "bogus"], "--set must be one of"),
        (["--set", "ami_test16", "--family", "nope"], "--family must be one of"),
        (["--set", "ami_test16", "--family", "diar"], "are required"),
        (
            [
                "--set",
                "ami_test16",
                "--family",
                "diar",
                "--system",
                "s",
                "--run",
                "/nonexistent",
                "--db-container",
                "c",
            ],
            "metrics.json not found",
        ),
        (["--unknown"], "Unknown argument"),
    ],
)
def test_bad_arguments_exit_2_before_any_script_runs(args, message):
    result = subprocess.run(
        ["bash", "-c", f'source "{_LIB}"; bench_parity "$@"', "bench_parity", *args],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=_REPO,
        check=False,
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert message in result.stderr


def test_the_ladder_needs_explicit_references(tmp_path):
    (tmp_path / "metrics.json").write_text("{}")
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{_LIB}"; bench_parity "$@"',
            "bench_parity",
            "--set",
            "ladder",
            "--family",
            "diar",
            "--system",
            "s",
            "--run",
            str(tmp_path),
            "--db-container",
            "c",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=_REPO,
        check=False,
    )

    assert result.returncode == 2
    assert "speed only" in result.stderr


def test_engine_metrics_without_a_url_is_refused(tmp_path):
    (tmp_path / "metrics.json").write_text("{}")
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{_LIB}"; bench_parity "$@"',
            "bench_parity",
            "--set",
            "ami_test16",
            "--family",
            "diar",
            "--system",
            "s",
            "--run",
            str(tmp_path),
            "--db-container",
            "c",
            "--engine-metrics",
            "--engine-gpu",
            "1",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=_REPO,
        check=False,
    )

    assert result.returncode == 2
    assert "--engine-url" in result.stderr


@pytest.mark.parametrize("gpu", [[], ["--engine-gpu", "one"]])
def test_engine_metrics_without_a_card_is_refused(tmp_path, gpu):
    (tmp_path / "metrics.json").write_text("{}")
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{_LIB}"; bench_parity "$@"',
            "bench_parity",
            "--set",
            "ami_test16",
            "--family",
            "diar",
            "--system",
            "s",
            "--run",
            str(tmp_path),
            "--db-container",
            "c",
            "--engine-metrics",
            "--engine-url",
            "http://e/metrics",
            *gpu,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=_REPO,
        check=False,
    )

    assert result.returncode == 2
    assert "--engine-gpu" in result.stderr


def test_help_is_exit_0():
    result = subprocess.run(
        ["bash", "-c", f'source "{_LIB}"; bench_parity --help'],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=_REPO,
        check=False,
    )

    assert result.returncode == 0
    assert "export -> score -> gate" in result.stdout
