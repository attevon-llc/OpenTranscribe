"""scripts/pipeline/cli.py: the true host line, --exclusive, and the GPU 0 idle preflight.

``prep`` runs in-process on a planted one-leg table, with git answers and the host-coordination
directory faked; the fake ``nvidia-smi`` and ``docker`` record every call they get.
"""

from __future__ import annotations

import fcntl
import os
import stat
from pathlib import Path

import pytest

from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

cli = load("cli")
model = load("model")

TRACKS = """
[tracks]
A = { cores = "0-15", pin = false }
B = { cores = "16-25", pin = false }
C = { cores = "26-37", pin = false }
D = { cores = "38-47", pin = false }
"""
LEG = """
[[leg]]
id = "one"
command = "true"
modes = ["prep"]
expected_s = 1
timeout_s = 10
"""


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A fake coordination dir, a fake git, and a seam that records what the lock files hold."""
    coord = tmp_path / "coord"
    coord.mkdir()
    gitdir = tmp_path / "gitdir"
    gitdir.mkdir()

    def fake_git(*args: str) -> str:
        return (
            str(gitdir) if "--absolute-git-dir" in args else ("" if args[0] == "status" else "abc")
        )

    monkeypatch.setattr(cli, "_git", fake_git)
    nice_calls: list[int] = []

    def fake_nice(n: int) -> int:
        nice_calls.append(n)
        return n

    monkeypatch.setattr(os, "nice", fake_nice)
    monkeypatch.setenv("OT_HOST_COORD_DIR", str(coord))
    monkeypatch.setenv("OT_PIPELINE_GPU_SLOTS", "1:1")
    monkeypatch.setenv("OT_PIPELINE_LOAD_INTERVAL_S", "0.1")
    monkeypatch.delenv("OT_PIPELINE_TRACKS", raising=False)
    monkeypatch.delenv("OT_GPU_BOOKED", raising=False)
    monkeypatch.delenv("OT_GPU0_RELAY_REF", raising=False)
    return coord, nice_calls


def _prep(tmp_path: Path, legs: str, *extra: str) -> int:
    table = write_table(tmp_path / "legs.toml", legs, TRACKS)
    code: int = cli.main(
        [
            "prep",
            "--expect-head",
            "abc",
            "--no-reuse",
            "--out",
            str(tmp_path / "out"),
            "--legs",
            str(table),
            *extra,
        ]
    )
    return code


def test_owner_line_states_the_selected_tracks_cores():
    table = model.Track
    tracks = {
        "A": table("A", tuple(range(16)), True),
        "B": table("B", tuple(range(16, 26)), True),
        "C": table("C", tuple(range(26, 38)), True),
    }
    env = {"OT_PIPELINE_TRACKS": "A,B"}
    picked = cli.select_tracks(tracks, env, exclusive=False)
    assert list(picked) == ["A", "B"]
    assert "cores=26 " in cli.owner_line("prep", picked, "S", 1)
    assert "cores=38 " in cli.owner_line("prep", cli.select_tracks(tracks, {}, False), "S", 1)
    assert list(cli.select_tracks(tracks, env, exclusive=True)) == ["A", "B", "C"]


def test_owner_line_written_during_a_shared_run(tmp_path, host):
    coord, nice_calls = host
    seen = tmp_path / "seen"
    leg = LEG.replace('"true"', f'"cp {coord}/overlap.owner {seen}"')
    assert _prep(tmp_path, leg) == 0
    line = seen.read_text()
    assert "ot-pipeline prep cores=48 " in line
    assert nice_calls == [19]
    assert (coord / "overlap.owner").read_text() == ""


def test_exclusive_takes_the_lock_exclusively_and_removes_its_line(tmp_path, host):
    coord, nice_calls = host
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import fcntl, sys\n"
        f"fh = open('{coord}/heavy.lock', 'a')\n"
        "try:\n    fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB); print('SHARED-OK')\n"
        "except BlockingIOError:\n    print('SHARED-REFUSED')\n"
    )
    seen = tmp_path / "seen"
    leg = LEG.replace('"true"', f'"cp {coord}/overlap.owner {seen}; python3 {probe} >> {seen}"')
    assert _prep(tmp_path, leg, "--exclusive") == 0
    text = seen.read_text()
    assert "EXCLUSIVE OT prep until " in text
    assert "SHARED-REFUSED" in text
    assert nice_calls == []
    assert (coord / "overlap.owner").read_text() == ""


def test_exclusive_waits_a_bounded_time_for_the_lock(tmp_path, host, monkeypatch):
    coord, _ = host
    monkeypatch.setenv("OT_PIPELINE_LOCK_WAIT_S", "0")
    with (coord / "heavy.lock").open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_SH)
        assert _prep(tmp_path, LEG, "--exclusive") == cli.EXIT_PRECONDITION


def test_exclusive_ignores_the_track_restriction(tmp_path, host, monkeypatch):
    coord, _ = host
    monkeypatch.setenv("OT_PIPELINE_TRACKS", "A")
    seen = tmp_path / "seen"
    assert (
        _prep(tmp_path, LEG.replace('"true"', f'"cp {coord}/overlap.owner {seen}"'), "--exclusive")
        == 0
    )
    assert "EXCLUSIVE OT prep" in seen.read_text()


def _fake_bin(tmp_path: Path, monkeypatch, apps: str, containers: str) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls.log"
    (bindir / "nvidia-smi").write_text(
        "#!/bin/sh\n"
        f'echo "nvidia-smi $*" >> {calls}\n'
        'case "$*" in *query-gpu*) printf "0, GPU-zero, 49140\\n1, GPU-one, 12288\\n2, GPU-two, 49140\\n";;\n'
        f'*query-compute-apps*) printf "{apps}";; esac\n'
    )
    (bindir / "docker").write_text(
        f'#!/bin/sh\necho "docker $*" >> {calls}\nprintf "{containers}"\n'
    )
    for f in bindir.iterdir():
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    return calls


BOOKED0 = {"OT_GPU_BOOKED": "0,1", "OT_GPU0_RELAY_REF": "relay-1"}


def test_gpu0_with_a_compute_process_leaves_the_pool(tmp_path, monkeypatch):
    calls = _fake_bin(tmp_path, monkeypatch, "GPU-zero, 4242, 900\\n", "")
    note = cli.gpu0_preflight(BOOKED0)
    assert note and "compute process" in note
    assert all(" stop" not in c and "kill" not in c for c in calls.read_text().splitlines())


def test_gpu0_with_a_tritonserver_container_leaves_the_pool(tmp_path, monkeypatch):
    calls = _fake_bin(tmp_path, monkeypatch, "", "triton-1 nvcr.io/nvidia/tritonserver:24\\n")
    note = cli.gpu0_preflight(BOOKED0)
    assert note and "tritonserver" in note
    assert all(
        c.startswith(("nvidia-smi --query", "docker ps")) for c in calls.read_text().splitlines()
    )


def test_idle_gpu0_stays_and_default_pool_never_queries_it(tmp_path, monkeypatch):
    calls = _fake_bin(tmp_path, monkeypatch, "", "other nginx\\n")
    assert cli.gpu0_preflight(BOOKED0) is None
    calls.write_text("")
    assert cli.gpu0_preflight({"OT_GPU_BOOKED": "1,2"}) is None
    assert calls.read_text() == ""


def test_gpu0_booked_without_a_relay_reference_exits_2(tmp_path, host, monkeypatch):
    monkeypatch.setenv("OT_GPU_BOOKED", "0,1")
    assert _prep(tmp_path, LEG) == cli.EXIT_MISUSE


def test_busy_gpu0_is_dropped_with_one_line_in_the_verdict(tmp_path, host, monkeypatch):
    monkeypatch.setenv("OT_GPU_BOOKED", "0,1")
    monkeypatch.setenv("OT_GPU0_RELAY_REF", "relay-1")
    calls = _fake_bin(tmp_path, monkeypatch, "GPU-zero, 4242, 900\\n", "")
    seen = tmp_path / "booked"
    leg = LEG.replace('"true"', f'"echo $OT_GPU_BOOKED > {seen}"')
    assert _prep(tmp_path, leg) == 0
    assert seen.read_text().strip() == "1"
    verdict = (tmp_path / "out" / "verdict.txt").read_text()
    assert verdict.count("GPU 0 dropped from this run") == 1
    assert all(
        c.startswith(("nvidia-smi --query", "docker ps")) for c in calls.read_text().splitlines()
    )
