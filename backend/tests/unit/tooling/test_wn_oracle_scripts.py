"""The native-Whisper oracle scripts (WN lane LN-A): pins, CPU-only help, windows, GPU guard.

The oracles are the judge of every other WN lane, so the tests pin what makes them trustworthy:
their inline dependency pins track the baseline's (`backend/requirements.txt`), they start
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

_REPO = Path(__file__).resolve().parents[4]
_DIR = _REPO / "scripts" / "bench" / "wn_oracle"
_MANIFEST = _REPO / "docs" / "results" / "benchmark-corpus" / "wn_oracle_windows.json"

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
    "search_semantics_ct2.py": {"ctranslate2", "transformers", "torch", "numpy"},
    "search_semantics_faster_whisper.py": {"faster-whisper", "numpy"},
    "oracle_gelu_table.py": {"torch", "numpy"},
    "oracle_mel.py": {"faster-whisper", "transformers", "numpy"},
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
    for line in (_REPO / "backend" / "requirements.txt").read_text().splitlines():
        m = re.match(r"([A-Za-z0-9_.-]+)==([^\s;#]+)", line)
        if m:
            pins[m[1].lower().replace("_", "-")] = m[2]
    return pins


@pytest.mark.parametrize("name", sorted(_REQUIRED))
def test_inline_pins_equal_the_baseline_pins(name: str) -> None:
    """Fails when the baseline moves (ctranslate2, faster-whisper, torch, ...) and an oracle does not."""
    requires_python, pins = _script_pins(name)
    # An oracle is a recorded reference: its interpreter is pinned as tightly as its packages.
    # An open ">=3.12" let uv pick CPython 3.15, for which torch 2.11.0 has no wheel.
    assert re.fullmatch(r"==3\.12\.\*", requires_python), (
        f"{name}: requires-python {requires_python!r} must be the bounded form '==3.12.*'"
    )
    assert _REQUIRED[name] <= set(pins), f"{name} is missing {_REQUIRED[name] - set(pins)}"
    baseline = _baseline_pins()
    drifted = {p: (v, baseline[p]) for p, v in pins.items() if p in baseline and baseline[p] != v}
    assert not drifted, f"{name}: script pin vs requirements.txt pin {drifted}"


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
    env = {**os.environ, "CUDA_DEVICE_ORDER": "PCI_BUS_ID", "CUDA_VISIBLE_DEVICES": visible}
    out = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert out.returncode != 0 and "refused" in out.stderr


def test_forbidden_gpu_list_comes_from_the_shared_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    """wn_common asks scripts/bench/bench_parallel/gpu_policy, not its own parser, which GPUs are off limits."""
    asked: list[object] = []

    def reader(environ: object) -> frozenset[int]:
        asked.append(environ)
        return frozenset({3})

    monkeypatch.setattr(wn_common, "forbidden_gpus_from_env", reader)
    monkeypatch.setenv("CUDA_DEVICE_ORDER", "PCI_BUS_ID")
    monkeypatch.setenv("OT_FORBIDDEN_GPUS", "0")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "3")
    with pytest.raises(SystemExit):
        wn_common.refuse_forbidden_gpu()
    assert asked
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    wn_common.refuse_forbidden_gpu()


def test_gpu_scripts_refuse_an_unset_selection_and_honour_the_forbidden_list() -> None:
    code = f"import sys; sys.path.insert(0, {str(_DIR)!r}); import wn_common; wn_common.require_gpu_selection(); print('ok')"
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in {"CUDA_VISIBLE_DEVICES", "OT_FORBIDDEN_GPUS", "CUDA_DEVICE_ORDER"}
    }
    pci = {**base, "CUDA_DEVICE_ORDER": "PCI_BUS_ID"}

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
    assert run({**pci, "CUDA_VISIBLE_DEVICES": "1"}).stdout.strip() == "ok"
    assert run({**pci, "CUDA_VISIBLE_DEVICES": "1", "OT_FORBIDDEN_GPUS": "0,1"}).returncode != 0
    # An nvidia-smi index under CUDA's default FASTEST_FIRST order names a different card.
    for order in (None, "FASTEST_FIRST"):
        env = {**base, "CUDA_VISIBLE_DEVICES": "1"} | (
            {"CUDA_DEVICE_ORDER": order} if order else {}
        )
        refused = run(env)
        assert refused.returncode != 0 and "CUDA_DEVICE_ORDER=PCI_BUS_ID" in refused.stderr


_KERNEL_LEG = _DIR / "run-kernel-leg.sh"
_PIPELINE_LEG = _DIR / "run-pipeline-leg.sh"
_NO_GPU_ENV = {
    k: v for k, v in os.environ.items() if k not in {"OT_FORBIDDEN_GPUS", "CUDA_VISIBLE_DEVICES"}
}


def _leg(
    script: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        env=env or _NO_GPU_ENV,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("script", [_KERNEL_LEG, _PIPELINE_LEG])
def test_leg_scripts_document_themselves(script: Path) -> None:
    done = _leg(script, "--help")
    assert done.returncode == 0 and "--gpu" in done.stdout and "--dry-run" in done.stdout


@pytest.mark.parametrize("script", [_KERNEL_LEG, _PIPELINE_LEG])
@pytest.mark.parametrize("gpu", ["0", "0,1", "1,0", "00", "x", ""])
def test_leg_scripts_refuse_gpu_zero_and_junk(script: Path, gpu: str) -> None:
    done = _leg(script, "--dry-run", "--gpu", gpu, "--out", "wn-leg-test-out")
    assert done.returncode == 2, done.stdout
    assert "+ " not in done.stdout, "nothing may be planned, let alone run, on a refused card"


@pytest.mark.parametrize("script", [_KERNEL_LEG, _PIPELINE_LEG])
def test_leg_scripts_need_an_explicit_gpu_and_honour_the_forbidden_list(script: Path) -> None:
    assert _leg(script, "--dry-run", "--out", "wn-leg-test-out").returncode == 2
    env = {**_NO_GPU_ENV, "OT_FORBIDDEN_GPUS": "0,1"}
    assert (
        _leg(script, "--dry-run", "--gpu", "1", "--out", "wn-leg-test-out", env=env).returncode == 2
    )
    assert (
        _leg(script, "--dry-run", "--gpu", "2", "--out", "wn-leg-test-out", env=env).returncode == 0
    )


@pytest.mark.parametrize("script", [_KERNEL_LEG, _PIPELINE_LEG])
@pytest.mark.parametrize("gpu", ["0", "x", "1;rm"])
def test_the_ordinal_check_alone_refuses_gpu_zero_and_junk(script: Path, gpu: str) -> None:
    """The forbidden list may be emptied by the environment; the ordinal check still holds."""
    env = {**_NO_GPU_ENV, "OT_FORBIDDEN_GPUS": ""}
    assert (
        _leg(script, "--dry-run", "--gpu", gpu, "--out", "wn-leg-test-out", env=env).returncode == 2
    )


def test_the_kernel_leg_plans_fetch_build_check_kernels_then_stages_per_model() -> None:
    done = _leg(
        _KERNEL_LEG,
        "--dry-run",
        "--gpu",
        "1",
        "--out",
        "K-9.json",
        "--models",
        "turbo,large-v3",
    )
    assert done.returncode == 0, done.stderr
    steps = [line for line in done.stdout.splitlines() if line.startswith("+ ")]
    kinds = [
        "fetch"
        if "kernel-builder.sh fetch" in s
        else "build"
        if "kernel-builder.sh build " in s
        else "check"
        if "kernel-builder.sh check " in s
        else "kernels"
        if " kernels --all " in s
        else "stages"
        if " stages " in s
        else "?"
        for s in steps
    ]
    assert kinds == ["fetch", "build", "check", "kernels", "stages", "stages"], steps
    assert "--project whisper" in steps[1] and "--project whisper --rebuild" in steps[2]
    assert "K-9.json" in steps[3]
    # The kernel cases load the embedded artifacts, which only the `kernels` feature builds in.
    assert "-p ot-whisper-bench --features kernels -- kernels --all " in steps[3], steps[3]
    assert "--model <models-dir>/turbo" in steps[4] and "--model <models-dir>/large-v3" in steps[5]


def _key_prefix(step: str) -> str:
    match = re.search(r"--key-prefix (\S+)", step)
    assert match, step
    return match[1]


def test_the_pipeline_leg_scores_both_sides_then_gates_each_set_and_mode() -> None:
    done = _leg(
        _PIPELINE_LEG,
        "--dry-run",
        "--gpu",
        "1",
        "--out",
        "P-9",
        "--models",
        "turbo",
        "--beam",
        "1,5",
        "--sets",
        "ami-test16,karpathy-10m,ladder",
    )
    assert done.returncode == 0, done.stderr
    steps = [line for line in done.stdout.splitlines() if line.startswith("+ ")]
    gates = [s for s in steps if "parity_gate.py" in s]
    assert [_key_prefix(g) for g in gates] == [
        "wn.ami_test16.greedy.",
        "wn.ami_test16.beam5.",
        "wn.karpathy_10m.greedy.",
        "wn.karpathy_10m.beam5.",
    ], "the ladder is speed only and has no gate"
    assert all("--family whisper" in g and "parity_thresholds.json" in g for g in gates)
    assert sum("score_asr_parity.py" in s for s in steps) == 8
    assert sum(" transcribe " in s for s in steps) == 6 and sum(" hyp " in s for s in steps) == 6
    assert not any(" sweep " in s for s in steps), "the timing sweep is opt-in (--with-sweep)"
    # Determinism per model, on that model's oracle windows (LN-C2's bench subcommand).
    assert steps[-1].endswith("P-9/turbo/determinism.json")
    assert " determinism --model <models-dir>/turbo --oracle <oracle-dir>/turbo " in steps[-1]
    assert all("CUDA_VISIBLE_DEVICES" not in s for s in steps)
    # Scored: the system directory inside each run's --out, never the run directory, which
    # also holds the timing, token and window files (scripts/bench/wn_oracle/wn_hyp_files.py).
    scored = [s for s in steps if "score_asr_parity.py" in s]
    assert all(re.search(r"--hyp \S+/hyp-\S+/<system> ", s) for s in scored), scored
    # The native side decodes the windows and prompt the faster-whisper run dumped.
    native = [s for s in steps if " transcribe " in s]
    assert all(
        re.search(r"--windows \S+/fw/hyp-(\S+)/windows .*--out \S+/native/hyp-\1$", s)
        for s in native
    ), native
    assert all("--tokenizer <fw-models-dir>/turbo/tokenizer.json" in s for s in native), native


def test_a_leg_that_would_run_needs_its_inputs() -> None:
    assert _leg(_KERNEL_LEG, "--gpu", "1", "--out", "K-9.json").returncode == 2
    assert _leg(_PIPELINE_LEG, "--gpu", "1", "--out", "P-9").returncode == 2


_THRESHOLDS = _REPO / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"
_GATE = _REPO / "scripts" / "bench" / "parity_gate.py"
_RUST_REPORT = (
    _REPO / "engine" / "crates" / "ot-whisper" / "tests" / "fixtures" / "score_tokens.json"
)


def _gate(
    scores: Path, prefix: str, thresholds: Path = _THRESHOLDS
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(_GATE),
            "--scores",
            str(scores),
            "--thresholds",
            str(thresholds),
            "--family",
            "whisper",
            "--key-prefix",
            prefix,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_gate_reads_the_wn_rows_on_the_report_the_rust_writer_produces() -> None:
    done = _gate(_RUST_REPORT, "wn.token_tf.o200.")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "window_identity" in done.stdout and "token_edit_rate" in done.stdout


def test_the_gate_fails_a_window_identity_below_the_floor(tmp_path: Path) -> None:
    doc = json.loads(_RUST_REPORT.read_text())
    doc["aggregate"]["window_identity"]["value"] = 0.90
    low = tmp_path / "low.json"
    low.write_text(json.dumps(doc))
    done = _gate(low, "wn.token_tf.o200.")
    assert done.returncode == 1 and "FAIL" in done.stdout


def test_a_relative_wn_row_without_its_baseline_is_an_input_error_not_a_pass(
    tmp_path: Path,
) -> None:
    done = _gate(_RUST_REPORT, "wn.ami_test16.greedy.")
    assert done.returncode == 2, (
        "the faster-whisper baseline file does not exist until a leg writes it"
    )


def test_the_whisper_family_without_a_prefix_still_means_the_baseline_rows(tmp_path: Path) -> None:
    scores = tmp_path / "s.json"
    scores.write_text(json.dumps({"schema": "ot-parity-score/v1", "aggregate": {}}))
    done = subprocess.run(
        [
            sys.executable,
            str(_GATE),
            "--scores",
            str(scores),
            "--thresholds",
            str(_THRESHOLDS),
            "--family",
            "whisper",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 2 and "wn." not in done.stderr.split("no aggregate metric")[0]


def test_the_ct2_gpu_oracle_reexecs_once_with_the_cuda12_libraries() -> None:
    """CTranslate2 4.8.4 dlopens libcublas.so.12 and cuDNN 9, which a CUDA 13 host lacks.

    The loader reads LD_LIBRARY_PATH only at process start, so the oracle re-executes itself once
    with the pinned pip wheels' library directories first, and does not loop.
    """
    dirs = ["/w/cublas/lib", "/w/cudnn/lib"]
    env = wn_common.cuda12_reexec_env({"LD_LIBRARY_PATH": "/already/there", "X": "y"}, lambda: dirs)
    assert env is not None
    assert env["LD_LIBRARY_PATH"].split(os.pathsep) == [*dirs, "/already/there"]
    assert env[wn_common.CUDA12_REEXEC_ENV] == "1"
    assert env["X"] == "y"

    assert wn_common.cuda12_reexec_env({}, lambda: dirs)["LD_LIBRARY_PATH"] == os.pathsep.join(dirs)

    def never() -> list[str]:
        raise AssertionError("the re-executed process must not look the libraries up again")

    assert wn_common.cuda12_reexec_env(env, never) is None


def test_the_faster_whisper_oracle_pins_the_cuda12_libraries_and_uses_them() -> None:
    _, pins = _script_pins("oracle_real_faster_whisper.py")
    assert {"nvidia-cublas-cu12", "nvidia-cudnn-cu12"} <= set(pins)
    assert "ensure_cuda12_runtime()" in (_DIR / "oracle_real_faster_whisper.py").read_text()


def _plan(*extra: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return _leg(
        _PIPELINE_LEG,
        "--dry-run",
        "--gpu",
        "2",
        "--out",
        "docs/results/benchmarks/v080/wn/P-9",
        "--models",
        "turbo",
        "--sets",
        "ami-test16",
        "--beam",
        "1",
        *extra,
        env=env,
    )


def _main_checkout() -> Path:
    common = subprocess.run(
        ["git", "-C", str(_REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return Path(common).parent


def test_the_pipeline_leg_keeps_hypotheses_out_of_the_committed_tree() -> None:
    done = _plan("--work-dir", "/scratch/wn-P-9")
    assert done.returncode == 0, done.stderr
    steps = [ln for ln in done.stdout.splitlines() if ln.startswith("+ ")]
    hyp = [s for s in steps if "hyp-" in s and "scores-" not in s]
    assert hyp and all("/scratch/wn-P-9/turbo/" in s for s in hyp), hyp
    scores = [s for s in steps if "score_asr_parity.py" in s]
    assert scores and all("--out docs/results/benchmarks/v080/wn/P-9/turbo/" in s for s in scores)


def test_the_pipeline_leg_defaults_work_dir_and_refs_to_the_main_checkout() -> None:
    done = _plan()
    assert done.returncode == 0, done.stderr
    main = _main_checkout()
    assert f"{main}/benchmark/results/v080/wn/P-9/turbo/" in done.stdout
    assert f"--ref {main}/benchmark/parity_refs/ami" in done.stdout


def test_the_pipeline_leg_refuses_missing_refs_before_running_anything(tmp_path: Path) -> None:
    done = _leg(
        _PIPELINE_LEG,
        "--gpu",
        "2",
        "--out",
        str(tmp_path / "out"),
        "--models-dir",
        str(tmp_path),
        "--fw-models-dir",
        str(tmp_path),
        "--oracle",
        str(tmp_path),
        "--refs",
        str(tmp_path / "no-such-refs"),
    )
    assert done.returncode == 2, done.stdout
    assert "no-such-refs" in done.stderr and "build_word_refs.py" in done.stderr
    assert "+ " not in done.stdout


def test_the_rtf_and_vram_sweep_is_opt_in() -> None:
    assert " sweep " not in _plan().stdout
    with_sweep = _plan("--with-sweep")
    assert with_sweep.returncode == 0, with_sweep.stderr
    assert " sweep " in with_sweep.stdout
    assert "exclusive lock" in _leg(_PIPELINE_LEG, "--help").stdout
