"""``release.sh build`` runs its host-arch legs through a bounded pool and stays fail-closed.

The legs were built back to back (391 s warm). ``run_host_legs`` in ``scripts/release/40-build.sh``
runs them ``OT_BUILD_HOST_JOBS`` at a time and must keep three properties:

* never more than ``jobs`` legs at once (the docker root is network storage; the bound is the
  protection);
* every leg that was started is reaped, and the FIRST failed leg in DECLARED order is named, whatever
  order the legs happened to finish in (``every-declared-leg-built`` is only a pass if all built);
* after a failure no further leg is started, and the logs replay in declared order.

The block is extracted verbatim and driven with a fake ``build_leg`` that records its concurrency.
"""

from __future__ import annotations

import os
import re
import subprocess  # runs the repo's own shell function against a fake leg builder
from pathlib import Path

import pytest

BUILD = Path(__file__).resolve().parents[4] / "scripts" / "release" / "40-build.sh"


def _block() -> str:
    text = BUILD.read_text(encoding="utf-8")
    match = re.search(
        r"^# --- BEGIN host-leg-pool ---\n(.*?)^# --- END host-leg-pool ---", text, re.M | re.S
    )
    assert match, "host-leg-pool markers missing from 40-build.sh"
    return match.group(1)


def _run(tmp_path: Path, jobs: int, legs: list[str], *, fail: str = "", slow: str = "") -> dict:
    """Drive run_host_legs; ``fail``/``slow`` name components, ``slow`` finishes last."""
    state = tmp_path / "state"
    state.mkdir()
    script = f"""
set -uo pipefail
BLUE='' GREEN='' RED='' NC=''
build_leg() {{
    local c="$1" p="$2"
    echo "$c" >> "{state}/started"
    # active count under a lock: the peak is what the bound promises
    ( flock 9; n=$(( $(cat "{state}/active" 2>/dev/null || echo 0) + 1 ))
      echo "$n" > "{state}/active"
      peak=$(cat "{state}/peak" 2>/dev/null || echo 0)
      (( n > peak )) && echo "$n" > "{state}/peak" ) 9>"{state}/lock"
    if [[ "$c" == "{slow}" ]]; then sleep 0.6; else sleep 0.2; fi
    echo "LOG-$c"
    ( flock 9; echo $(( $(cat "{state}/active") - 1 )) > "{state}/active" ) 9>"{state}/lock"
    [[ " {fail} " == *" $c "* ]] && return 1
    return 0
}}
{_block()}
run_host_legs {jobs} {" ".join(f"'{leg}'" for leg in legs)} 2>"{state}/stderr"
echo "BUILT=$host_pool_built FAILED=$host_pool_failed"
"""
    proc = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, env=os.environ
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    started = (state / "started").read_text().split() if (state / "started").exists() else []
    peak = int((state / "peak").read_text()) if (state / "peak").exists() else 0
    summary = re.search(r"BUILT=(\d+) FAILED=(.*)", proc.stdout)
    assert summary, proc.stdout
    built, failed = summary.groups()
    return {
        "started": started,
        "peak": peak,
        "built": int(built),
        "failed": failed,
        "stderr": (state / "stderr").read_text(),
    }


LEGS = [f"c{i}|linux/amd64" for i in range(6)]


@pytest.mark.unit
def test_the_pool_never_exceeds_its_bound_and_builds_every_leg(tmp_path):
    out = _run(tmp_path, 3, LEGS)

    assert out["peak"] == 3, out
    assert out["built"] == 6 and out["failed"] == ""
    assert sorted(out["started"]) == [leg.split("|")[0] for leg in LEGS]


@pytest.mark.unit
def test_one_job_is_strictly_serial(tmp_path):
    out = _run(tmp_path, 1, LEGS)

    assert out["peak"] == 1, out
    assert out["built"] == 6


@pytest.mark.unit
def test_the_first_failed_leg_in_declared_order_is_named_even_if_it_finishes_last(tmp_path):
    # c0 is slow and fails, c1 fails fast and finishes first: declared order still names c0.
    legs = ["c0|linux/amd64", "c1|linux/amd64", "c2|linux/amd64"]
    out = _run(tmp_path, 3, legs, fail="c0 c1", slow="c0")

    assert out["failed"] == "c0 linux/amd64"
    assert out["built"] == 1


@pytest.mark.unit
def test_a_failure_stops_new_legs_but_reaps_the_running_ones(tmp_path):
    # jobs=2: c0 fails at once; c1 is running and must still be reaped; c2.. must never start.
    legs = [f"c{i}|linux/amd64" for i in range(5)]
    out = _run(tmp_path, 2, legs, fail="c0", slow="c1")

    assert out["failed"] == "c0 linux/amd64"
    assert "c3" not in out["started"] and "c4" not in out["started"], out
    assert "c1" in out["started"]
    assert out["built"] >= 1  # c1 finished and was counted, not abandoned


@pytest.mark.unit
def test_logs_replay_in_declared_order(tmp_path):
    legs = ["c0|linux/amd64", "c1|linux/amd64", "c2|linux/amd64"]
    out = _run(tmp_path, 3, legs, slow="c0")

    logs = [line for line in out["stderr"].splitlines() if line.startswith("LOG-")]
    assert logs == ["LOG-c0", "LOG-c1", "LOG-c2"], out["stderr"]


@pytest.mark.unit
def test_concurrent_host_legs_are_the_default_with_an_opt_out():
    text = BUILD.read_text(encoding="utf-8")
    assert 'OT_BUILD_HOST_CONCURRENT:-true}" == "true"' in text
    assert "OT_BUILD_HOST_JOBS:-3" in text
