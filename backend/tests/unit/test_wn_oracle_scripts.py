"""The native-Whisper oracle scripts (WN lane LN-A): pins, CPU-only help, windows, GPU guard.

The oracles are the judge of every other WN lane, so the tests pin what makes them trustworthy:
their inline dependency pins track the baseline's (`backend/requirements-ci.txt`), they start
without torch, the committed windows manifest is well formed, and the GPU scripts refuse GPU 0.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_DIR = _REPO / "scripts" / "wn_oracle"
_MANIFEST = _REPO / "docs" / "benchmark-corpus" / "wn_oracle_windows.json"

if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import wn_common
import wn_windows

# The baseline's pins: each script must carry the packages it imports, pinned.
_REQUIRED = {
    "gen_synth_model.py": {"torch", "transformers", "tokenizers", "numpy"},
    "oracle_synth_transformers.py": {"torch", "transformers", "safetensors", "numpy"},
    "oracle_synth_ct2.py": {"ctranslate2", "transformers", "torch", "tokenizers", "numpy"},
    "oracle_real_transformers.py": {"torch", "transformers", "faster-whisper", "safetensors"},
    "oracle_real_faster_whisper.py": {"faster-whisper", "ctranslate2", "onnxruntime"},
    "make_windows_manifest.py": {"faster-whisper", "onnxruntime"},
}
_BLOCK = re.compile(r"(?m)^# /// script$\s(?P<body>(?:^#(?: .*)?$\s)+?)^# ///$")


def _script_pins(name: str) -> tuple[str, dict[str, str]]:
    """``(requires-python, {package: version})`` from a script's PEP 723 block."""
    text = (_DIR / name).read_text()
    match = _BLOCK.search(text)
    assert match, f"{name}: no PEP 723 inline metadata block"
    body = "\n".join(
        line[2:] if line.startswith("# ") else "" for line in match["body"].splitlines()
    )
    meta = tomllib.loads(body)
    pins = {}
    for dep in meta["dependencies"]:
        package, sep, version = dep.partition("==")
        assert sep and re.fullmatch(r"[0-9][0-9A-Za-z.]*", version), (
            f"{name}: {dep!r} is not an exact pin"
        )
        pins[package] = version
    return meta["requires-python"], pins


def _baseline_pins() -> dict[str, str]:
    pins = {}
    for line in (_REPO / "backend" / "requirements-ci.txt").read_text().splitlines():
        m = re.match(r"([A-Za-z0-9_.-]+)==([^\s;#]+)", line)
        if m:
            pins[m[1].lower().replace("_", "-")] = m[2]
    return pins


@pytest.mark.parametrize("name", sorted(_REQUIRED))
def test_inline_pins_equal_the_baseline_pins(name: str) -> None:
    """Fails when the baseline moves (ctranslate2, faster-whisper, torch, ...) and an oracle does not."""
    requires_python, pins = _script_pins(name)
    assert requires_python.startswith(">=3.12")
    assert _REQUIRED[name] <= set(pins), f"{name} is missing {_REQUIRED[name] - set(pins)}"
    baseline = _baseline_pins()
    drifted = {p: (v, baseline[p]) for p, v in pins.items() if p in baseline and baseline[p] != v}
    assert not drifted, f"{name}: script pin vs requirements-ci pin {drifted}"


def test_every_oracle_script_declares_its_pins() -> None:
    scripts = {p.name for p in _DIR.glob("*.py") if _BLOCK.search(p.read_text())}
    assert scripts == set(_REQUIRED)


_BLOCKED = "torch transformers faster_whisper ctranslate2 safetensors tokenizers onnxruntime"


@pytest.mark.parametrize("name", sorted(_REQUIRED))
def test_help_runs_without_the_heavy_packages(name: str) -> None:
    """`--help` must work on a machine with none of the oracle dependencies installed."""
    code = (
        "import sys, runpy\n"
        f"for m in {_BLOCKED.split()!r}: sys.modules[m] = None\n"
        f"sys.path.insert(0, {str(_DIR)!r})\n"
        f"sys.argv = [{name!r}, '--help']\n"
        f"runpy.run_path({str(_DIR / name)!r}, run_name='__main__')\n"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60, check=False
    )
    assert out.returncode == 0, out.stderr
    assert "usage:" in out.stdout


def test_synthetic_layout_matches_whispers_shape() -> None:
    layout = wn_common.synth_layout()
    assert layout["timestamp_begin"] == 2048 - 1501
    assert layout["no_timestamps"] == layout["timestamp_begin"] - 1
    assert layout["eot"] + 1 == layout["sot"]
    assert layout["languages"]["en"] == layout["sot"] + 1
    assert layout["translate"] + 1 == layout["transcribe"]
    assert layout["text_vocab"] == layout["eot"]


@pytest.mark.parametrize(
    ("count", "k", "skip", "expected"),
    [
        (10, 5, frozenset(), [1, 3, 5, 7, 9]),
        (10, 3, frozenset(), [1, 5, 8]),
        (10, 20, frozenset(), list(range(10))),
        (10, 0, frozenset(), []),
        (10, 5, frozenset({1, 3, 5, 7, 9}), [0, 2, 4, 6, 8]),
        (6, 4, frozenset({0, 1}), [2, 3, 4, 5]),
    ],
)
def test_pick_evenly_is_deterministic_and_skips(
    count: int, k: int, skip: frozenset[int], expected: list[int]
) -> None:
    assert wn_windows.pick_evenly(count, k, skip) == expected
    assert not set(expected) & skip


def _manifest() -> dict:
    doc: dict = json.loads(_MANIFEST.read_text())
    return doc


def test_windows_manifest_is_well_formed() -> None:
    doc = _manifest()
    assert doc["schema"] == "ot-wn-oracle-windows/v1"
    o20, o200 = doc["sets"]["O20"], doc["sets"]["O200"]
    assert o200[: len(o20)] == o20, "O200 must start with every O20 window"
    assert len(o20) == 21  # 5 windows from each of 4 AMI dev meetings, plus clip30
    seen = set()
    for item in o200:
        source = doc["sources"][item["source"]]
        assert re.fullmatch(r"[0-9a-f]{64}", source["audio_sha256"])
        assert source["root"] in {"datasets", "karpathy", "lid_clips"} and not source[
            "audio"
        ].startswith("/")
        key = (item["source"], item["window"], tuple(map(tuple, item["ranges"])))
        assert key not in seen, f"duplicate window {key[:2]}"
        seen.add(key)
        flat = [x for r in item["ranges"] for x in r]
        assert flat == sorted(flat) and all(a < b for a, b in item["ranges"]), item
        assert item["samples"] == sum(b - a for a, b in item["ranges"])
        assert item["samples"] <= 30 * 16000 + 16000, "a window is at most 30 s"
        if source["decoded_samples"]:
            assert item["ranges"][-1][1] <= source["decoded_samples"]


def test_windows_manifest_says_what_it_is_missing() -> None:
    doc = _manifest()
    lid = [i for i in doc["sets"]["O200"] if doc["sources"][i["source"]]["corpus"] == "lid"]
    assert (len(lid) == 40) or any(p.startswith("lid:") for p in doc["pending"])
    corpora = {doc["sources"][i["source"]]["corpus"] for i in doc["sets"]["O200"]}
    assert {"ami", "karpathy"} <= corpora


@pytest.mark.parametrize("visible", ["0", "0,1", "1,0", "x"])
def test_gpu_scripts_refuse_a_forbidden_gpu(visible: str) -> None:
    code = f"import sys; sys.path.insert(0, {str(_DIR)!r}); import wn_common; wn_common.require_gpu_selection()"
    env = {**os.environ, "CUDA_VISIBLE_DEVICES": visible}
    out = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert out.returncode != 0 and "refused" in out.stderr


def test_gpu_scripts_refuse_an_unset_selection_and_honour_the_forbidden_list() -> None:
    code = f"import sys; sys.path.insert(0, {str(_DIR)!r}); import wn_common; wn_common.require_gpu_selection(); print('ok')"
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in {"CUDA_VISIBLE_DEVICES", "OT_FORBIDDEN_GPUS"}
    }

    def run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )

    assert run(base).returncode != 0
    assert run({**base, "CUDA_VISIBLE_DEVICES": "1"}).stdout.strip() == "ok"
    assert run({**base, "CUDA_VISIBLE_DEVICES": "1", "OT_FORBIDDEN_GPUS": "0,1"}).returncode != 0
