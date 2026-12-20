"""The engine VRAM sampler writes a bounded TSV from ``nvidia-smi`` and exits 4 without it."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = (
    Path(__file__).resolve().parents[4] / "scripts" / "bench" / "perf" / "engine-vram-sample.sh"
)
HEADER = "ts\tphase\tkind\tidx_or_pid\tmib\tcontainer"

FAKE_NVIDIA_SMI = """#!/bin/bash
case "$*" in
    *query-gpu*) printf '0, 1000\\n1, 2000\\n' ;;
    *query-compute-apps*) printf '4242, 777\\n' ;;
esac
"""
# Prints a container whose id is the 64-hex string the test writes into the fake cgroup.
FAKE_DOCKER = "#!/bin/bash\nprintf '%s ot-engine\\n' \"$FAKE_CONTAINER_ID\"\n"


def _fake_bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("nvidia-smi", FAKE_NVIDIA_SMI), ("docker", FAKE_DOCKER)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    return bin_dir


def _run(
    tmp_path: Path, *args: str, path: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": path, "HOME": str(tmp_path), **(env or {})},
        timeout=60,
    )


def test_two_ticks_write_a_header_gpu_rows_and_app_rows_with_the_phase(tmp_path: Path) -> None:
    bin_dir = _fake_bin(tmp_path)
    phase = tmp_path / "phase"
    phase.write_text("transcribe\n")
    out = tmp_path / "vram.tsv"
    result = _run(
        tmp_path,
        "--out",
        str(out),
        "--phase-file",
        str(phase),
        "--seconds",
        "2",
        "--interval",
        "0.4",
        path=f"{bin_dir}:/usr/bin:/bin",
        env={"FAKE_CONTAINER_ID": "a" * 64},
    )
    assert result.returncode == 0, result.stderr
    lines = out.read_text().splitlines()
    assert lines[0] == HEADER
    rows = [line.split("\t") for line in lines[1:]]
    gpu = [r for r in rows if r[2] == "gpu"]
    app = [r for r in rows if r[2] == "app"]
    assert len(gpu) >= 4 and len(gpu) % 2 == 0  # two cards per tick, at least two ticks
    assert [r[3:5] for r in gpu[:2]] == [["0", "1000"], ["1", "2000"]]
    assert all(r[1] == "transcribe" for r in rows)
    assert [r[3:] for r in app[:1]] == [["4242", "777", "?"]]  # no cgroup entry for the pid


def test_the_container_name_comes_from_the_process_cgroup(tmp_path: Path) -> None:
    bin_dir = _fake_bin(tmp_path)
    container_id = "ab12" * 16
    cgroup = tmp_path / "proc" / "4242" / "cgroup"
    cgroup.parent.mkdir(parents=True)
    cgroup.write_text(f"0::/system.slice/docker-{container_id}.scope\n")
    out = tmp_path / "vram.tsv"
    result = _run(
        tmp_path,
        "--out",
        str(out),
        "--seconds",
        "1",
        path=f"{bin_dir}:/usr/bin:/bin",
        env={"FAKE_CONTAINER_ID": container_id, "OT_PROC_ROOT": str(tmp_path / "proc")},
    )
    assert result.returncode == 0, result.stderr
    apps = [line.split("\t") for line in out.read_text().splitlines() if "\tapp\t" in line]
    assert apps
    assert all(row[3:] == ["4242", "777", "ot-engine"] for row in apps)


def test_without_nvidia_smi_nothing_is_measured_and_it_exits_4(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    for tool in ("bash", "dirname", "sed", "env"):
        (empty / tool).symlink_to(
            next(p for d in ("/usr/bin", "/bin") if (p := Path(d) / tool).exists())
        )
    out = tmp_path / "vram.tsv"
    result = _run(tmp_path, "--out", str(out), path=str(empty))
    assert result.returncode == 4
    assert not out.exists()


def test_misuse_exits_2_and_help_names_the_slot_it_feeds(tmp_path: Path) -> None:
    assert _run(tmp_path, path="/usr/bin:/bin").returncode == 2
    helped = _run(tmp_path, "--help", path="/usr/bin:/bin")
    assert helped.returncode == 0
    assert "OT_ENGINE_SLOT_MIB" in helped.stdout
