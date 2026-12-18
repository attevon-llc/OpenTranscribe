"""The paper run's extended identity (plan section 2.5): card detail, host facts, stack images."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
sys.path.insert(0, str(_SCRIPTS))
try:
    ident = importlib.import_module("bench_identity")
finally:
    sys.path.remove(str(_SCRIPTS))

_SMI_LIST = "1, NVIDIA GeForce RTX 3080 Ti, 00000000:04:00.0\n"
_SMI_DETAIL = (
    "GPU-272aeadc-8082, 94.02.71.00.CA, 620.70.10, 350.00 W, "
    "[Requested functionality has been deprecated], [N/A], 12288 MiB\n"
)
_SMI_PLAIN = "| NVIDIA-SMI 620.70.10   KMD Version: 620.70.10   CUDA UMD Version: 13.5 |\n"
_FILES = {
    "/proc/cpuinfo": (
        "processor : 0\nmodel name : Intel Xeon E5\nphysical id : 0\n"
        "processor : 1\nmodel name : Intel Xeon E5\nphysical id : 1\n"
    ),
    "/proc/loadavg": "2.50 3.00 3.10 1/100 42",
    "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor": "schedutil",
    "/sys/bus/pci/devices/0000:04:00.0/numa_node": "0",
}


def _run(cmd: list[str]) -> str:
    if cmd[0] == "nvidia-smi" and any(a.startswith("--query-gpu=uuid") for a in cmd):
        return _SMI_DETAIL
    if cmd[0] == "nvidia-smi" and any(a.startswith("--query-gpu=index") for a in cmd):
        return _SMI_LIST
    if cmd[0] == "nvidia-smi":
        return _SMI_PLAIN
    if cmd[:2] == ["docker", "version"]:
        return "29.10.1\n"
    if cmd[:2] == ["docker", "ps"]:
        return "engine\topentranscribe-engine:abc\nbackend\topentranscribe-backend:abc\n"
    if cmd[:3] == ["docker", "image", "inspect"]:
        return f'sha256:{cmd[-1][-3:]}id\t["repo@sha256:{cmd[-1][-3:]}"]\n'
    if "status" in cmd:
        return ""
    return "deadbeef\n"


def test_gpu_details_keep_numbers_and_turn_unfillable_cells_into_none():
    got = ident.gpu_details(1, _run)
    assert got["uuid"] == "GPU-272aeadc-8082"
    assert got["driver_version"] == "620.70.10"
    assert got["cuda_umd_version"] == "13.5"
    assert got["clocks_applications_graphics"] is None  # "[Requested functionality ...]"
    assert got["clocks_applications_memory"] is None


def _read(path: str) -> str | None:
    return _FILES.get(path)


def test_host_identity_reads_cpu_numa_governor_and_load():
    got = ident.host_identity("00000000:04:00.0", _run, _read)
    assert got["cpu_model"] == "Intel Xeon E5"
    assert (got["cpu_threads"], got["cpu_sockets"]) == (2, 2)
    assert got["gpu_numa_node"] == "0"
    assert got["cpu_governor"] == "schedutil"
    assert got["loadavg"].startswith("2.50")
    assert got["docker_version"] == "29.10.1"


def test_stack_identity_maps_each_service_to_its_image_id_and_digests():
    got = ident.stack_identity("otfresh-ppc", _run)
    assert got["project"] == "otfresh-ppc"
    assert set(got["images"]) == {"engine", "backend"}
    assert got["images"]["engine"].startswith("sha256:")
    assert got["repo_digests"]["backend"][0].startswith("repo@sha256:")


def test_extended_identity_embeds_the_base_block_unchanged_and_names_the_card():
    got = ident.extended_identity(1, "otfresh-ppc", {"CUDA_DEVICE_ORDER": "PCI_BUS_ID"}, _run)
    assert got["commit"] == "deadbeef"
    assert got["gpu"]["pci_bus_id"] == "00000000:04:00.0"
    assert got["gpu_detail"]["vbios_version"] == "94.02.71.00.CA"
    assert got["host"]["gpu_numa_node"] in (None, "0")
    assert got["stack"]["project"] == "otfresh-ppc"
    json.dumps(got)  # every value is plain JSON


def test_metrics_json_carries_the_epoch_window_of_every_file(tmp_path: Path):
    sys.path.insert(0, str(_SCRIPTS))
    try:
        from bench_parallel.models import BatchResult
        from bench_parallel.models import FileResult
        from bench_parallel.report_files import write_reports
    finally:
        sys.path.remove(str(_SCRIPTS))
    fr = FileResult(
        "u1",
        "a.wav",
        100.0,
        wall_start=1000.5,
        wall_end=1010.25,
        wall_elapsed=9.75,
        status="completed",
    )
    batch = BatchResult(batch_size=1, wall_elapsed=9.75, file_results=[fr])
    write_reports([batch], tmp_path)
    (entry,) = json.loads((tmp_path / "metrics.json").read_text())["files"]
    assert (entry["start_epoch_s"], entry["end_epoch_s"]) == (1000.5, 1010.25)
