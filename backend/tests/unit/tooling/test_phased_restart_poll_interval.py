"""``perform_phased_restart`` polls /health/ready every second, inside the same 900 s deadline.

It slept 5 s between polls, so a backend that turned healthy right after a poll still cost up to
5 s on every upgrade start. The interval is shortened, the deadline is not: the loop must still
give up after ``STACK_HEALTH_TIMEOUT`` seconds, and the extra `docker compose ps` hard-fail probe
must not stretch that deadline by running once per second.
"""

from __future__ import annotations

from pathlib import Path

from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import requires_install_scripts
from tests.unit.support._shell_extract import run_shell

pytestmark = requires_install_scripts

CHAIN = "-f docker-compose.yml"


def _lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


def _run(tmp_path: Path, *, healthy_after: int | None) -> tuple[str, list[str], list[str]]:
    """Run the loop with a curl that turns healthy on poll ``healthy_after`` (None: never)."""
    sleeps = tmp_path / "sleep.calls"
    calls = tmp_path / "docker.calls"
    polls = tmp_path / "polls"
    ready = "-1" if healthy_after is None else str(healthy_after)
    snippet = f"""
RED=''; YELLOW=''; GREEN=''; BLUE=''; NC=''
STACK_HEALTH_TIMEOUT=900
read_env_value() {{ echo ""; }}
curl() {{
  case "$*" in
    *"/health/ready"*)
      n=$(( $(cat {polls} 2>/dev/null || echo 0) + 1 )); echo "$n" > {polls}
      [ "$n" -gt {ready} ] && [ {ready} -ge 0 ] && return 0
      return 7 ;;
  esac
  return 7
}}
sleep() {{ echo "$1" >> {sleeps}; }}
docker() {{
  echo "$*" >> {calls}
  case "$*" in *" ps -a --format "*) echo "running:0" ;; esac
  return 0
}}
{extract_function(MANAGER, "perform_phased_restart")}
perform_phased_restart "{CHAIN}"
echo "RC:$?"
"""
    out = run_shell(snippet)
    return out, _lines(sleeps), _lines(calls)


def test_polls_every_second(tmp_path: Path) -> None:
    out, sleeps, _ = _run(tmp_path, healthy_after=3)

    assert "RC:0" in out, out
    assert sleeps == ["1", "1", "1"], sleeps


def test_the_deadline_is_still_the_configured_timeout(tmp_path: Path) -> None:
    """Must fire: with a 1 s interval the loop must still stop after 900 s of waiting, not 900 polls of 5 s."""
    out, sleeps, _ = _run(tmp_path, healthy_after=None)

    assert "RC:1" in out, out
    assert "failed to become healthy within 900s" in out, out
    assert {*sleeps} == {"1"}, sleeps
    assert sum(int(s) for s in sleeps) == 900, sum(int(s) for s in sleeps)


def test_the_container_state_probe_is_not_run_every_second(tmp_path: Path) -> None:
    """A `docker compose ps` per second would add its own cost to every poll and stretch the deadline."""
    _, sleeps, calls = _run(tmp_path, healthy_after=None)
    probes = [c for c in calls if " ps -a --format " in c]

    assert 0 < len(probes) <= len(sleeps) // 5 + 1, (len(probes), len(sleeps))
