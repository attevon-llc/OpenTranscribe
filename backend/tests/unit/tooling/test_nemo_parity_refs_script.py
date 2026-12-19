"""``scripts/engine/nemo-parity-refs.sh`` argument handling and command construction.

The dumps themselves need a GPU and several GB of NeMo, so what is pinned here is the part that
decides which card the container gets, which image it runs and where the dumpers find their
inputs: the ``--dry-run`` output. The LibriSpeech manifest writer is exercised on a synthetic tree.
"""

from __future__ import annotations

import importlib.util
import json
import os
import struct
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "engine" / "nemo-parity-refs.sh"
MANIFEST = ROOT / "scripts" / "lib" / "librispeech_manifest.py"
DIGEST = "sha256:e5b65587bce7de595f299855d7385fe7fca39b8a74baa261ba1b7147afa78e58"


@pytest.fixture(autouse=True)
def _isolated_host_state(tmp_path_factory, monkeypatch):
    """Keep the script off the host: its uv cache and the scriptrs clone it needs both default to
    paths outside the test's tmp dir (the main checkout's scratch, a sibling upstream clone), so a
    unit run on a host or in a gate container without them failed on state no test creates."""
    host = tmp_path_factory.mktemp("nemo-host")
    nemo = host / "clones" / "scriptrs" / "dev-tools" / "nemo"
    nemo.mkdir(parents=True)
    (nemo / "uv.lock").write_text("")
    monkeypatch.setenv("OT_UPSTREAM_CLONES", str(host / "clones"))
    monkeypatch.setenv("UV_CACHE_DIR", str(host / "uv-cache"))


def _run(*args: str, forbidden: str | None = "0") -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ("OT_FORBIDDEN_GPUS", "NEMO_REFS_DIR")}
    if forbidden is not None:
        env["OT_FORBIDDEN_GPUS"] = forbidden
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env=env,
    )


def _docker_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("+ docker run ")]


def test_help_exits_zero_and_names_every_command():
    result = _run("--help")
    assert result.returncode == 0
    for command in ("fetch-data", "setup", "smoke", "run --gpu N", "env"):
        assert command in result.stdout


def test_run_needs_an_explicit_gpu(tmp_path):
    result = _run("run", "--dry-run", "--work", str(tmp_path))
    assert result.returncode == 2
    assert "explicit --gpu" in result.stderr


@pytest.mark.parametrize(
    ("gpu", "forbidden"),
    [("0", None), ("0", "0"), ("2", "0,2"), ("2", "0 2"), ("abc", "")],
)
def test_run_refuses_a_forbidden_or_malformed_card(tmp_path, gpu, forbidden):
    """Unset OT_FORBIDDEN_GPUS still forbids card 0, the host's unrelated workload."""
    result = _run("run", "--gpu", gpu, "--dry-run", "--work", str(tmp_path), forbidden=forbidden)
    assert result.returncode == 2
    assert _docker_lines(result.stdout) == []


def test_an_empty_forbidden_list_allows_card_zero(tmp_path):
    result = _run("run", "--gpu", "0", "--dry-run", "--work", str(tmp_path), forbidden="")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("command", ["setup", "smoke", "fetch-data"])
def test_gpu_is_refused_on_steps_that_use_none(tmp_path, command):
    result = _run(command, "--gpu", "1", "--dry-run", "--work", str(tmp_path))
    assert result.returncode == 2


def test_unknown_set_and_argument_are_refused(tmp_path):
    assert _run("run", "--gpu", "1", "--set", "v9", "--dry-run").returncode == 2
    assert _run("run", "--gpu", "1", "--bogus").returncode == 2
    assert _run("frobnicate").returncode == 2


def test_dry_run_pins_the_card_image_and_mounts(tmp_path):
    nemo = tmp_path / "in" / "m.nemo"
    result = _run(
        "run",
        "--gpu",
        "1",
        "--set",
        "p110m",
        "--nemo-110m",
        str(nemo),
        "--work",
        str(tmp_path / "w"),
        "--dry-run",
    )
    assert result.returncode == 0, result.stderr
    (line,) = _docker_lines(result.stdout)
    assert "--gpus device=1 " in line
    assert "-e CUDA_DEVICE_ORDER=PCI_BUS_ID " in line
    assert f"@{DIGEST} " in line
    assert "--pull never " in line
    work = tmp_path / "w"
    assert (
        f"-v {work}/data/librispeech-test-clean:/shared/datasets/librispeech-test-clean:ro" in line
    )
    assert f"-v {nemo}:/shared/models/parakeet-tdt_ctc-110m/parakeet-tdt_ctc-110m.nemo:ro" in line
    assert f"-v {work}/refs:/refs " in line
    assert line.endswith("dump_ref.py --version tdt-ctc-110m --out /refs/parakeet-ref/tdt-ctc-110m")
    # a dry run writes nothing
    assert not work.exists()


def test_dry_run_of_every_set_covers_the_lookaheads_the_tests_read(tmp_path):
    result = _run("run", "--gpu", "1", "--dump", "3", "--work", str(tmp_path), "--dry-run")
    assert result.returncode == 0, result.stderr
    p110m, english, multilingual = _docker_lines(result.stdout)
    assert "dump_ref.py --version tdt-ctc-110m" in p110m
    assert english.endswith(
        "stream_ref.py --model nemotron-en --lookahead 13 --lookahead 6 --lookahead 1 "
        "--lookahead 0 --dump 3 --limit 3 --out /refs/nemotron-stream-ref"
    )
    assert multilingual.endswith(
        "stream_ref.py --model nemotron-3.5 --lang en-US --lookahead 13 --lookahead 3 "
        "--dump 3 --limit 3 --out /refs/nemotron-stream-ref"
    )


@pytest.mark.parametrize("dump", ["0", "-1", "x"])
def test_dump_must_be_a_positive_count(tmp_path, dump):
    result = _run("run", "--gpu", "1", "--dump", dump, "--work", str(tmp_path), "--dry-run")
    assert result.returncode == 2


def test_env_prints_the_variables_the_parity_tests_read(tmp_path):
    result = _run("env", "--work", str(tmp_path))
    assert result.returncode == 0
    refs = tmp_path / "refs"
    assert result.stdout.splitlines()[1:] == [
        f"export SCRIPTRS_NEMO_REF={refs}/parakeet-ref",
        f"export SCRIPTRS_STREAM_REF={refs}/nemotron-stream-ref",
        f"export OT_NEMOTRON_STREAM_REF={refs}/nemotron-stream-ref/nemotron-en",
        f"export OT_NEMOTRON35_STREAM_REF={refs}/nemotron-stream-ref/nemotron-3.5",
    ]


def test_setup_installs_the_frozen_lock_in_the_container_without_a_gpu(tmp_path):
    result = _run("setup", "--work", str(tmp_path), "--dry-run")
    assert result.returncode == 0, result.stderr
    (line,) = _docker_lines(result.stdout)
    assert "--gpus" not in line
    assert line.endswith(f"@{DIGEST} uv sync --frozen")


# --- manifest writer ---------------------------------------------------------------------


def _manifest_module():
    spec = importlib.util.spec_from_file_location("librispeech_manifest", MANIFEST)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _flac(path: Path, rate: int, samples: int) -> None:
    """A FLAC marker and a STREAMINFO block holding ``rate`` and ``samples``, no frames."""
    packed = (rate << 44) | (0 << 41) | (15 << 36) | samples
    block = struct.pack(">HH", 4096, 4096) + b"\0" * 6 + struct.pack(">Q", packed) + b"\0" * 16
    path.write_bytes(b"fLaC" + bytes([0x80, 0, 0, 34]) + block)


def _tree(root: Path, rates: dict[str, int]) -> None:
    chapter = root / "LibriSpeech" / "test-clean" / "61" / "70968"
    chapter.mkdir(parents=True)
    lines = []
    for utt_id, rate in rates.items():
        _flac(chapter / f"{utt_id}.flac", rate, 16000 * 3 + 8000)
        lines.append(f"{utt_id} HELLO WORLD")
    (chapter / "61-70968.trans.txt").write_text("\n".join(reversed(lines)) + "\n")


def test_manifest_rows_are_sorted_with_container_paths_and_flac_durations(tmp_path):
    module = _manifest_module()
    _tree(tmp_path, {"61-70968-0000": 16000, "61-70968-0001": 16000})
    out = tmp_path / "manifest.jsonl"
    assert (
        module.main(
            [
                "--root",
                str(tmp_path),
                "--prefix",
                "/shared/x/",
                "--out",
                str(out),
                "--expected",
                "2",
            ]
        )
        == 0
    )
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [row["id"] for row in rows] == ["61-70968-0000", "61-70968-0001"]
    assert rows[0] == {
        "id": "61-70968-0000",
        "audio_filepath": "/shared/x/LibriSpeech/test-clean/61/70968/61-70968-0000.flac",
        "duration": 3.5,
        "text": "hello world",
    }


def test_manifest_refuses_an_incomplete_subset(tmp_path):
    module = _manifest_module()
    _tree(tmp_path, {"61-70968-0000": 16000})
    out = tmp_path / "manifest.jsonl"
    assert module.main(["--root", str(tmp_path), "--prefix", "/p", "--out", str(out)]) == 1
    assert not out.exists()


def test_manifest_refuses_audio_that_is_not_16_khz(tmp_path):
    module = _manifest_module()
    _tree(tmp_path, {"61-70968-0000": 8000})
    with pytest.raises(module.ManifestError, match="8000 Hz"):
        module.build_rows(tmp_path, "/p")


def test_manifest_refuses_a_file_that_is_not_flac(tmp_path):
    module = _manifest_module()
    bad = tmp_path / "x.flac"
    bad.write_bytes(b"RIFF" + b"\0" * 40)
    with pytest.raises(module.ManifestError, match="not a FLAC file"):
        module.flac_streaminfo(bad)


def test_a_venv_made_in_the_container_counts_as_set_up(tmp_path):
    # The venv's python links to the container's interpreter (/usr/local/bin/python3.12), which the
    # host does not have, so "is bin/python executable" is false on the host for a good venv.
    work = tmp_path / "w"
    (work / "venv" / "bin").mkdir(parents=True)
    (work / "venv" / "bin" / "python").symlink_to("/nonexistent/container/python3.12")
    (work / "venv" / "pyvenv.cfg").write_text("home = /usr/local/bin\n")
    manifest = work / "data" / "librispeech-test-clean" / "manifest.jsonl"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}\n")
    scriptrs = tmp_path / "scriptrs"
    (scriptrs / "dev-tools" / "nemo").mkdir(parents=True)
    (scriptrs / "dev-tools" / "nemo" / "uv.lock").write_text("")
    checkpoint = tmp_path / "m.nemo"
    checkpoint.write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_docker = bin_dir / "docker"
    fake_docker.write_text("#!/bin/bash\nexit 0\n")
    fake_docker.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("OT_FORBIDDEN_GPUS", "NEMO_REFS_DIR")}
    env.update(OT_FORBIDDEN_GPUS="0", PATH=f"{bin_dir}:{env['PATH']}")
    result = subprocess.run(
        [
            "/bin/bash",
            str(SCRIPT),
            "run",
            "--gpu",
            "1",
            "--set",
            "p110m",
            "--work",
            str(work),
            "--scriptrs",
            str(scriptrs),
            "--nemo-110m",
            str(checkpoint),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env=env,
    )
    assert "no venv" not in result.stderr, result.stderr
    assert result.returncode == 0, result.stderr
