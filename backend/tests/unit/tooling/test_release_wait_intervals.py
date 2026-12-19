"""The rehearsal's waits poll often but keep their deadlines (speed plan RH-4).

A poll that sleeps 5 or 10 s loses half an interval per wait. The interval may shrink; the
deadline (wall clock, or the attempt count times the interval) must not move. Real bash runs the
real functions under a fake clock: `sleep` advances it, `date +%s` reads it.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

RT = Path(__file__).resolve().parents[4] / "scripts" / "release-tests"
LIB = RT / "lib"

_CLOCK = r"""
CLOCK="$TMPDIR_T/clock"; SLEPT="$TMPDIR_T/slept"; echo 1000 > "$CLOCK"; : > "$SLEPT"
date() { cat "$CLOCK"; }
sleep() { echo "$1" >> "$SLEPT"; echo $(( $(cat "$CLOCK") + $1 )) > "$CLOCK"; }
curl() { return 22; }
export -f date sleep curl
"""


def _run(tmp_path: Path, body: str) -> tuple[int, list[int]]:
    script = f'set -uo pipefail\nTMPDIR_T="{tmp_path}"\n{_CLOCK}\n{body}\n'
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    slept = [int(x) for x in (tmp_path / "slept").read_text().split()]
    return proc.returncode, slept


def _check_deadline(slept: list[int], deadline: int, max_interval: int) -> None:
    assert slept and max(slept) <= max_interval, slept
    # The loop ends on the first check at or after the deadline: never short of it, at most one
    # interval past it.
    assert deadline <= sum(slept) < deadline + max_interval, (sum(slept), slept)


@pytest.mark.unit
def test_health_poll_is_one_second_and_keeps_its_deadline(tmp_path: Path) -> None:
    rc, slept = _run(
        tmp_path,
        f'API_BASE=http://x/api; source "{LIB}/api-client.sh"; ac_wait_for_health 30',
    )
    assert rc == 1  # ac_die: the deadline passed
    _check_deadline(slept, 30, 1)


@pytest.mark.unit
def test_frontend_poll_is_one_second_and_keeps_its_deadline(tmp_path: Path) -> None:
    rc, slept = _run(
        tmp_path,
        f'API_BASE=http://x/api; source "{LIB}/api-client.sh"; ac_wait_for_frontend http://x 30',
    )
    assert rc == 1  # warns and returns 1
    _check_deadline(slept, 30, 1)


@pytest.mark.unit
def test_file_status_poll_is_two_seconds_and_keeps_its_deadline(tmp_path: Path) -> None:
    rc, slept = _run(
        tmp_path,
        f'API_BASE=http://x/api; source "{LIB}/api-client.sh"\n'
        "ac_dump_failure_diagnostics() { :; }\n"
        "ac_wait_for_file_status abc 40",
    )
    assert rc == 1
    _check_deadline(slept, 40, 2)


@pytest.mark.unit
def test_stock_container_wait_is_one_second_and_keeps_its_deadline(tmp_path: Path) -> None:
    text = (LIB / "guardrails.sh").read_text(encoding="utf-8")
    fn = re.search(r"^gr_wait_for_stock_containers_gone\(\) \{.*?^\}", text, re.S | re.M)
    assert fn, "gr_wait_for_stock_containers_gone not found"
    rc, slept = _run(
        tmp_path,
        "docker() { echo opentranscribe-backend-1; }\ngr_ok() { :; }\ngr_warn() { :; }\n"
        f"{fn.group(0)}\ngr_wait_for_stock_containers_gone 12 opentranscribe",
    )
    assert rc == 3
    assert max(slept) == 1 and sum(slept) == 12, slept


_POLL_FILES = (
    "feature-checks.sh",
    "upgrade-phases-assert.sh",
    "upgrade-phases-rollback-run.sh",
)


@pytest.mark.unit
@pytest.mark.parametrize("name", _POLL_FILES)
def test_attempt_counts_and_counters_follow_the_sleep_interval(name: str) -> None:
    """`seq 1 $((T / N))` and `waited + N` must use the N of the sleep that follows, so a shorter
    sleep never shortens the deadline."""
    lines = (LIB / name).read_text(encoding="utf-8").splitlines()
    found = 0
    for i, line in enumerate(lines):
        m = re.search(r"seq 1 \$\(\(\w+ / (\d+)", line) or re.search(
            r"(?:waited|hit_wait)=\$\(\((?:waited|hit_wait) \+ (\d+)\)\)", line
        )
        if not m:
            continue
        n = m.group(1)
        window = lines[i : i + 14] if "seq" in line else lines[max(0, i - 2) : i + 1]
        sleeps = [m2.group(1) for m2 in (re.search(r"sleep (\d+)", w) for w in window) if m2]
        assert sleeps and sleeps[0] == n, (name, i + 1, line, sleeps)
        found += 1
    assert found, name


@pytest.mark.unit
@pytest.mark.parametrize("name", ("api-client.sh", "feature-checks.sh", *_POLL_FILES[1:]))
def test_no_poll_sleeps_five_or_ten_seconds(name: str) -> None:
    text = (LIB / name).read_text(encoding="utf-8")
    assert not re.search(r"^\s*sleep (5|10)\s*$", text, re.M), name
