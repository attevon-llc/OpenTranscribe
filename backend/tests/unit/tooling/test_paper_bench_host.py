"""GPU telemetry parsing and summaries, the pre-window checks, shared host lock files, step runner."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from bench_parallel import gpu_telemetry as gt
from paper_bench import hostcheck
from paper_bench import steps

pytestmark = pytest.mark.unit

_GPU_LINE = "00000000:04:00.0, 5136, 37, 36.44, 16.42, 210, 405, 0x0000000000000001"
_APPS = (
    "3796145, 3806, 00000000:04:00.0, ot-engine\n"
    "3801553, 1242, 00000000:04:00.0, /usr/local/bin/python3.13\n"
    "42, 900, 00000000:01:00.0, other-card\n"
    "43, [N/A], 00000000:04:00.0, hidden\n"
)


def test_gpu_line_parses_decimals_and_hex_throttle_mask():
    got = gt.parse_gpu_line(_GPU_LINE)
    assert (got.pci_bus_id, got.used_mib, got.util_pct) == ("00000000:04:00.0", 5136, 37)
    assert got.temp_c == 36.44 and got.power_w == 16.42
    assert (got.sm_mhz, got.mem_mhz, got.throttle_mask) == (210, 405, 1)
    assert gt.throttle_flags(got.throttle_mask) == []  # bit 1 is "gpu idle", not a cut


def test_unfillable_cells_become_none_and_a_short_line_is_an_error():
    got = gt.parse_gpu_line("00000000:04:00.0, 100, [N/A], 40.0, [Not Supported], 210, 405, 0x0")
    assert got.util_pct is None and got.power_w is None
    with pytest.raises(ValueError, match="expected 8 cells"):
        gt.parse_gpu_line("00000000:04:00.0, 100")


def test_compute_apps_are_filtered_to_the_sampled_card_and_unreadable_rows_dropped():
    apps = gt.parse_apps(_APPS, "00000000:04:00.0")
    assert [(a.pid, a.used_mib) for a in apps] == [(3796145, 3806), (3801553, 1242)]
    assert apps[1].name == "/usr/local/bin/python3.13"


def test_throttle_flags_name_only_the_clock_cutting_reasons():
    assert gt.throttle_flags(0x4 | 0x20) == ["sw_power_cap", "sw_thermal_slowdown"]
    assert gt.throttle_flags(0x1 | 0x2) == []


def _sample(t, procs, power=100.0, mask=0, cpu=0):
    gpu = gt.GpuReading("00000000:04:00.0", sum(procs) + 400, 80, 61.0, power, 1800, 9000, mask)
    apps = [gt.ProcessMemory(i, m, "00000000:04:00.0", "p") for i, m in enumerate(procs)]
    return gt.TelemetrySample(t, gpu, apps, 5.0, {"c": cpu})


def test_window_summary_sums_processes_integrates_power_and_diffs_cpu():
    samples = [
        _sample(0.0, [1000], cpu=0),
        _sample(1.0, [1500, 700], power=100.0, cpu=1_000_000),
        _sample(2.0, [1200], power=100.0, mask=0x4, cpu=3_000_000),
        _sample(9.0, [9000], cpu=9_000_000),
    ]
    got = gt.summarize_window(samples, 0.0, 2.0, idle_power_w=20.0)
    assert got["peak_vram_process_mib"] == 2200  # two processes summed, not the single largest
    assert got["peak_vram_device_mib"] == 2600
    assert got["energy_j"] == pytest.approx(200.0)  # 100 W for 2 s by trapezoid
    assert got["energy_incremental_j"] == pytest.approx(160.0)  # minus 20 W idle x 2 s
    assert got["cpu_s"] == {"c": 3.0}
    assert got["throttle_flags"] == ["sw_power_cap"]
    assert got["pci_bus_id"] == "00000000:04:00.0"
    assert gt.summarize_window(samples, 100.0, 101.0) == {"n_samples": 0}


def test_sampler_names_the_pci_bus_id_it_sampled(monkeypatch):
    def fake_run(cmd):
        return _GPU_LINE + "\n" if any(a.startswith("--query-gpu") for a in cmd) else _APPS

    monkeypatch.setattr(gt, "_run", fake_run)
    sampler = gt.GpuTelemetrySampler(1)
    sample = sampler.sample_once()
    assert sample is not None and sampler.pci_bus_id == "00000000:04:00.0"
    assert sample.process_used_mib == 3806 + 1242


def test_a_failing_nvidia_smi_gives_no_sample_instead_of_a_wrong_one(monkeypatch):
    def broken(cmd):
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(gt, "_run", broken)
    assert gt.GpuTelemetrySampler(1).sample_once() is None


def test_cgroup_counters_read_from_the_docker_scope(tmp_path: Path, monkeypatch):
    scope = tmp_path / "docker-abc.scope"
    scope.mkdir()
    (scope / "cpu.stat").write_text("usage_usec 123456\nuser_usec 100000\n")
    (scope / "memory.peak").write_text("1048576\n")
    monkeypatch.setattr(gt, "CGROUP_ROOT", tmp_path)
    assert gt.read_cpu_usec("abc") == 123456
    assert gt.read_memory_peak_bytes("abc") == 1048576
    assert gt.read_cpu_usec("missing") is None


# ---- host checks --------------------------------------------------------------------------


def _obs(**over):
    base = {
        "load1": 3.0,
        "gpu_temp_c": 40.0,
        "gpu_processes": 0,
        "throttle_flags": (),
        "gpu_index": 1,
    }
    return hostcheck.Observation(**{**base, **over})


def test_a_quiet_host_passes_the_timing_rules():
    verdict = hostcheck.evaluate(_obs(), hostcheck.TIMING)
    assert (verdict.ok, verdict.problems) == (True, [])


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"load1": 9.0}, "load"),
        ({"load1": None}, "load"),
        ({"gpu_temp_c": 55.0}, "temperature"),
        ({"gpu_processes": 2}, "compute process"),
        ({"throttle_flags": ("sw_power_cap",)}, "throttling"),
        ({"gpu_index": 0}, "forbidden"),
    ],
)
def test_each_timing_rule_is_named_when_it_fails(over, needle):
    verdict = hostcheck.evaluate(_obs(**over), hostcheck.TIMING)
    assert not verdict.ok
    assert any(needle in p for p in verdict.problems)


def test_the_forbidden_card_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("OT_FORBIDDEN_GPUS", "2")
    assert hostcheck.evaluate(_obs(gpu_index=0), hostcheck.TIMING).ok
    verdict = hostcheck.evaluate(_obs(gpu_index=2), hostcheck.TIMING)
    assert any("forbidden" in p for p in verdict.problems)


def test_shared_legs_tolerate_other_gpu_processes_and_heat_but_not_load_above_forty():
    assert hostcheck.evaluate(
        _obs(load1=39.0, gpu_temp_c=80.0, gpu_processes=3), hostcheck.SHARED
    ).ok
    assert not hostcheck.evaluate(_obs(load1=41.0), hostcheck.SHARED).ok


def test_overlap_lines_are_added_and_removed_without_touching_other_projects(tmp_path: Path):
    path, lock = tmp_path / "overlap.owner", tmp_path / "overlap.owner.lock"
    path.write_text("other-project | tests | cores=8 | since x\n")
    mine = hostcheck.overlap_line("paper A-C", 6, "2026-12-08T22:00:00")
    hostcheck.add_overlap(mine, path, lock)
    assert mine in path.read_text() and "other-project" in path.read_text()
    hostcheck.remove_overlap(mine, path, lock)
    assert path.read_text() == "other-project | tests | cores=8 | since x\n"
    assert mine.startswith("opentranscribe | paper A-C | cores=6 | since ")


def test_hold_line_and_owner_file(tmp_path: Path):
    path = tmp_path / "overlap.owner"
    assert hostcheck.hold_in_effect(path) is False
    path.write_text("HOLD opentranscribe e2e until 23:00\n")
    assert hostcheck.hold_in_effect(path) is True
    owner = tmp_path / "heavy.lock.owner"
    hostcheck.write_owner("opentranscribe | paper window", owner)
    assert owner.read_text() == "opentranscribe | paper window\n"
    hostcheck.clear_owner(owner)
    assert not owner.exists()


# ---- step runner --------------------------------------------------------------------------


def test_dry_run_prints_every_step_and_executes_none(tmp_path: Path):
    marker = tmp_path / "ran"
    lines: list[str] = []
    runner = steps.Runner(True, lines.append)
    runner.run(
        [
            steps.Step("touch", ("touch", str(marker)), env={"X": "1"}),
            steps.Step("call", call=lambda ctx: marker.write_text("x")),
        ]
    )
    assert not marker.exists()
    assert lines[0] == f"+ X=1 touch {marker}"
    assert lines[1] == "+ [python] call"


def test_capture_feeds_placeholders_of_later_steps():
    lines: list[str] = []
    runner = steps.Runner(False, lines.append)
    runner.run(
        [
            steps.Step("name", ("echo", "pg-container"), capture="db"),
            steps.Step("use", ("echo", "{db}", "{unknown}"), capture="out"),
        ]
    )
    assert runner.ctx["db"] == "pg-container"
    assert runner.ctx["out"] == "pg-container {unknown}"


def test_non_zero_exit_and_timeout_are_step_errors():
    runner = steps.Runner(False, lambda _: None)
    with pytest.raises(steps.StepError, match="exit 3"):
        runner.run([steps.Step("bad", ("sh", "-c", "exit 3"))])
    with pytest.raises(steps.StepError, match="timed out"):
        runner.run([steps.Step("slow", ("sleep", "5"), timeout_s=1)])


def test_a_sampled_step_starts_and_stops_its_sampler_even_when_it_fails():
    events: list[str] = []

    class Fake:
        samples: list = []

        def start(self):
            events.append("start")

        def stop(self):
            events.append("stop")

    runner = steps.Runner(False, lambda _: None, Fake)
    with pytest.raises(steps.StepError):
        runner.run([steps.Step("bench", ("sh", "-c", "exit 1"), sampled=True)])
    assert events == ["start", "stop"] and len(runner.samplers) == 1


class _NvmlError(Exception):
    pass


def _fake_nvml(counter: list[int] | None) -> SimpleNamespace:
    """The slice of pynvml the sampler uses; ``counter`` is the cumulative energy in mJ."""
    state = SimpleNamespace(opened=False)

    def energy(handle):
        if counter is None:
            raise _NvmlError("not supported")
        return counter.pop(0) if len(counter) > 1 else counter[0]

    def init():
        state.opened = True

    return SimpleNamespace(
        state=state,
        NVMLError=_NvmlError,
        nvmlInit=init,
        nvmlDeviceGetHandleByIndex=lambda index: ("handle", index),
        nvmlDeviceGetTotalEnergyConsumption=energy,
    )


def test_energy_is_the_counter_difference_when_nvml_answers():
    nvml = _fake_nvml([5_000_000, 5_000_000, 5_030_000])
    sampler = gt.GpuTelemetrySampler(1, nvml=nvml)
    assert nvml.state.opened and sampler._read_energy_mj() == 5_000_000
    samples = [_sample(t, [100]) for t in (0.0, 1.0, 2.0)]
    for s, mj in zip(samples, (5_000_000, 5_010_000, 5_030_000), strict=True):
        s.energy_mj = mj
    out = gt.summarize_window(samples, 0.0, 2.0, idle_power_w=10.0)
    assert out["energy_method"] == "nvml-total-energy-counter"
    assert out["energy_j"] == 30.0 and out["energy_incremental_j"] == 10.0


def test_energy_falls_back_to_sampled_power_without_the_counter():
    sampler = gt.GpuTelemetrySampler(1, nvml=_fake_nvml(None))
    assert sampler._nvml is None and sampler._read_energy_mj() is None
    out = gt.summarize_window([_sample(t, [100]) for t in (0.0, 1.0, 2.0)], 0.0, 2.0)
    assert out["energy_method"] == "sampled-power-trapezoid" and out["energy_j"] == 200.0


def test_without_a_lock_dir_nothing_is_written_or_read(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("HOST_COORD_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    hostcheck.write_owner("opentranscribe | paper window")
    hostcheck.add_overlap(hostcheck.overlap_line("paper A-C", 6, "now"))
    assert hostcheck.hold_in_effect() is False
    assert list(tmp_path.iterdir()) == []


def test_the_lock_dir_comes_from_the_environment(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOST_COORD_DIR", str(tmp_path))
    line = hostcheck.overlap_line("paper A-C", 6, "now")
    hostcheck.add_overlap(line)
    hostcheck.write_owner("opentranscribe | paper window")
    assert (tmp_path / "overlap.owner").read_text() == line + "\n"
    assert (tmp_path / "heavy.lock.owner").exists()
    (tmp_path / "overlap.owner").write_text("HOLD opentranscribe e2e\n")
    assert hostcheck.hold_in_effect() is True
    hostcheck.clear_owner()
    assert not (tmp_path / "heavy.lock.owner").exists()
