#!/usr/bin/env python3
"""Inject engine faults into a ``--fresh`` stack under load and judge whether it heals itself.

    scripts/bench/perf/load/fault_inject.py --fresh perf1337 --out RUN_DIR [--rounds 3] [--every 180]
                                      [--outage-s 60] [--grace-s 120] [--settle-s 1500]

The acceptance test for the engine-role self-healing (``backend/app/services/engine_roles``,
issue #1385). Run by ``run.sh --faults`` beside Locust; the load is what makes the faults land on
work in flight. Each round, ``--every`` seconds apart, does one of two things to the stack's
``ot-engine`` container, alternating:

- ``restart``: ``docker restart -t GRACE`` (the engine drains on SIGTERM, then starts and loads its
  models again; while it loads, its roles answer 503);
- ``outage``: ``docker stop -t GRACE``, ``--outage-s`` seconds down (connection refused), then
  ``docker start``.

Graceful stops only: the container gets SIGTERM and its drain time, never a signal from here to a
process inside it. GPU 0 is never touched (the engine of a fresh stack runs on its own card).

Every ``--sample-s`` it counts the ``search_indexing`` / ``speaker_embedding`` / ``redaction_detection`` task rows that are
``waiting`` (parked on an engine role) or ``pending`` / ``in_progress`` (retrying or running), into
``RUN_DIR/faults.csv``. After the last round it keeps sampling until no row waits, at most
``--settle-s`` (the re-drive runs in ``system.health_check`` every 10 minutes, so the default
covers two passes). ``RUN_DIR/faults.json`` holds the verdict: ``healed`` when nothing waits at the
end, the most rows ever seen waiting (the waiting state was visible), and the seconds from the
last fault to healed. Exit 0 healed, 1 not healed, 2 refused or the stack could not be read.

Standard library only, never reads a secret (psql runs inside the Postgres container).
"""

from __future__ import annotations

import argparse
import csv
import json
import string
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import scenario
from sampler import PG_SHELL, project_containers

ENGINE_SERVICE = 'ot-engine'
PG_SERVICE = 'postgres'
#: The task types that park on an engine role (``app/tasks/engine_roles/engine_role_targets.py``).
TASK_TYPES = ('search_indexing', 'speaker_embedding', 'redaction_detection')
COUNT_SQL = string.Template(
    "SELECT status, count(*) FROM task WHERE task_type IN ('${types}') "
    "AND status IN ('waiting', 'pending', 'in_progress') GROUP BY status"
).substitute(types="','".join(TASK_TYPES))
DOCKER_TIMEOUT_S = 600.0


@dataclass
class Verdict:
    """What the run showed."""

    rounds: int
    max_waiting: int = 0
    final: dict[str, int] = field(default_factory=dict)
    healed: bool = False
    seconds_to_heal: float | None = None

    def as_json(self) -> str:
        """The verdict as the JSON written to ``faults.json``."""
        return json.dumps(self.__dict__, indent=2, sort_keys=True)


def parse_counts(psql_out: str) -> dict[str, int]:
    """``psql -AtF,`` rows ``status,count`` -> ``{status: count}`` (missing statuses are 0)."""
    counts = {'waiting': 0, 'pending': 0, 'in_progress': 0}
    for line in psql_out.splitlines():
        status, _, value = line.partition(',')
        if status in counts and value.strip().isdigit():
            counts[status] = int(value)
    return counts


def is_healed(counts: dict[str, int]) -> bool:
    """Healed: no task waits on an engine role any more."""
    return counts.get('waiting', 0) == 0


def _docker(*argv: str) -> None:
    subprocess.run(['docker', *argv], check=True, timeout=DOCKER_TIMEOUT_S, capture_output=True)


def _service_container(project: str, service: str) -> str:
    matches = [cid for cid, svc in project_containers(project).items() if svc == service]
    if len(matches) != 1:
        raise RuntimeError(f'{project}: expected one {service} container, found {len(matches)}')
    return str(matches[0])


class Run:
    """The fault timeline against one stack, writing ``faults.csv`` as it goes."""

    def __init__(self, project: str, out: Path, sample_s: float) -> None:
        """Find the stack's Postgres container and open ``faults.csv`` under ``out``."""
        self.project = project
        self.sample_s = sample_s
        self.pg = _service_container(project, PG_SERVICE)
        self._csv = (out / 'faults.csv').open('a', newline='')
        self._rows = csv.writer(self._csv)
        self._rows.writerow(['ts', 'kind', 'name', 'value'])

    def close(self) -> None:
        """Close ``faults.csv``."""
        self._csv.close()

    def record(self, kind: str, name: str, value: object) -> None:
        """Append one timestamped row to ``faults.csv`` and flush it."""
        self._rows.writerow([f'{time.time():.3f}', kind, name, value])
        self._csv.flush()

    def counts(self) -> dict[str, int]:
        """Count the engine-role task rows by status now, and record them."""
        proc = subprocess.run(
            ['docker', 'exec', self.pg, 'sh', '-c', PG_SHELL, COUNT_SQL],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        counts = parse_counts(proc.stdout)
        for status, value in counts.items():
            self.record('tasks', status, value)
        return counts

    def observe_for(self, seconds: float, verdict: Verdict) -> dict[str, int]:
        """Sample until ``seconds`` pass; returns the last counts."""
        deadline = time.monotonic() + seconds
        counts = self.counts()
        while time.monotonic() < deadline:
            verdict.max_waiting = max(verdict.max_waiting, counts['waiting'])
            time.sleep(min(self.sample_s, max(0.0, deadline - time.monotonic())))
            counts = self.counts()
        verdict.max_waiting = max(verdict.max_waiting, counts['waiting'])
        return counts

    def fault(self, round_no: int, outage_s: float, grace_s: int) -> None:
        """Restart the engine (even rounds) or stop it for ``outage_s`` (odd rounds)."""
        engine = _service_container(self.project, ENGINE_SERVICE)
        if round_no % 2 == 0:
            self.record('fault', 'restart', round_no)
            _docker('restart', '-t', str(grace_s), engine)
            return
        self.record('fault', 'stop', round_no)
        _docker('stop', '-t', str(grace_s), engine)
        time.sleep(outage_s)
        self.record('fault', 'start', round_no)
        _docker('start', engine)


def main(argv: list[str] | None = None) -> int:
    """Run the rounds, wait for the stack to heal, write the verdict; the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n', 1)[0])
    parser.add_argument('--fresh', required=True)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--every', type=float, default=180.0, help='seconds between faults')
    parser.add_argument('--outage-s', type=float, default=60.0)
    parser.add_argument('--grace-s', type=int, default=120, help='SIGTERM drain time')
    parser.add_argument('--settle-s', type=float, default=1500.0)
    parser.add_argument('--sample-s', type=float, default=10.0)
    args = parser.parse_args(argv)
    try:
        target = scenario.resolve_target(args.fresh)
    except scenario.NotIsolatedError as exc:
        print(f'fault_inject: {exc}', file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    verdict = Verdict(rounds=args.rounds)
    try:
        run = Run(target.compose_project, args.out, args.sample_s)
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        print(f'fault_inject: cannot read the stack: {exc}', file=sys.stderr)
        return 2
    try:
        for round_no in range(args.rounds):
            run.observe_for(args.every, verdict)
            run.fault(round_no, args.outage_s, args.grace_s)
        last_fault = time.monotonic()
        counts = run.counts()
        while not is_healed(counts) and time.monotonic() - last_fault < args.settle_s:
            counts = run.observe_for(min(args.sample_s * 6, args.settle_s), verdict)
        verdict.final = counts
        verdict.healed = is_healed(counts)
        if verdict.healed:
            verdict.seconds_to_heal = round(time.monotonic() - last_fault, 1)
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        print(f'fault_inject: the stack could not be read or faulted: {exc}', file=sys.stderr)
        return 2
    finally:
        run.close()
    (args.out / 'faults.json').write_text(verdict.as_json() + '\n')
    print(verdict.as_json())
    return 0 if verdict.healed else 1


if __name__ == '__main__':
    sys.exit(main())
