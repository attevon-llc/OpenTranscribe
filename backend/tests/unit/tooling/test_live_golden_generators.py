"""The live golden generators fail closed and write goldens in a stable, readable layout.

The generators in ``scripts/bench/live_goldens/`` run an unmodified reference implementation and write
the fixtures the Rust ports are tested against. Two properties are testable without the
references or torch: a generator that is not given the pinned reference stops before it writes
anything, and the writer's layout is valid JSON that round-trips.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
GOLDENS = REPO / "scripts" / "bench" / "live_goldens"
TIMEOUT_S = 120
EXIT_REFERENCE = 2

sys.path.insert(0, str(GOLDENS))
golden_io = importlib.import_module("golden_io")


def _run(generator: str, refs_dir: Path, out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(GOLDENS / generator),
            "--refs-dir",
            str(refs_dir),
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
        cwd=REPO,
    )


@pytest.mark.parametrize(
    "generator",
    ["gen_vad_iter.py", "gen_endpoint_rules.py", "gen_la2.py", "gen_diart.py", "gen_diart_many.py"],
)
def test_a_missing_reference_stops_the_generator_before_it_writes(generator, tmp_path):
    out = tmp_path / "out"

    result = _run(generator, tmp_path / "no-refs", out)

    assert result.returncode == EXIT_REFERENCE
    assert "is missing" in result.stderr
    assert not out.exists()


def test_the_alignatt_generator_checks_its_reference_before_running_anything(tmp_path):
    out = tmp_path / "out"
    result = subprocess.run(
        [
            sys.executable,
            str(GOLDENS / "gen_alignatt.py"),
            "--refs-dir",
            str(tmp_path / "no-refs"),
            "--out",
            str(out),
            "--model",
            str(tmp_path / "no-model.pt"),
            "--audio",
            str(tmp_path / "no-audio.wav"),
        ],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_S,
        check=False,
        cwd=REPO,
    )

    assert result.returncode == EXIT_REFERENCE
    assert "is missing" in result.stderr
    assert not out.exists()


def test_a_tampered_reference_stops_the_generator(tmp_path):
    tampered = tmp_path / "refs" / "sherpa_onnx" / "sherpa-onnx" / "csrc"
    tampered.mkdir(parents=True)
    (tampered / "endpoint.h").write_text("rule1{false, 2.0, 0}\n")
    (tampered / "endpoint.cc").write_text("// not the pinned file\n")

    result = _run("gen_endpoint_rules.py", tmp_path / "refs", tmp_path / "out")

    assert result.returncode == EXIT_REFERENCE
    assert "endpoint.h has sha256" in result.stderr


def test_the_writer_layout_is_json_that_round_trips():
    doc = {
        "a": 1,
        "rows": [[0, 1, [2], 2], [3, 4, [], 0]],
        "nested": [{"k": [0.5, 1.5], "empty": {}}],
        "text": "é",
    }

    text = golden_io.dumps(doc)

    assert json.loads(text) == doc
    assert text.endswith("}\n")
    assert "  [0, 1, [2], 2],\n  [3, 4, [], 0]\n" in text
