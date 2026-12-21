"""Run one leg as a subprocess and record what happened: its log, its verdict, the timeline rows.

Each leg runs as ``bash -c <command>`` in its own session (so its whole process tree is one
process group), optionally pinned to a CPU track with ``taskset -c``, its output in
``<out>/<leg>.log``. The exit code is read by the leg's contract, the same two contracts
``scripts/test/test-matrix.sh`` uses. A leg that outlives its timeout, or a run that is
interrupted, gets SIGTERM on its process group and time to stop; nothing here ever sends
SIGKILL, because a CUDA process killed that way can wedge the GPU until the host reboots.

Docs: asyncio subprocesses (docs.python.org/3/library/asyncio-subprocess.html), ``os.killpg``
(docs.python.org/3/library/os.html#os.killpg).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import os
import signal
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .model import Leg, Verdict

#: sysexits.h EX_SOFTWARE: the wrapped runner's own harness broke, so no test verdict exists.
EXIT_HARNESS = 70
TIMELINE_COLUMNS = (
    'leg',
    'start_utc',
    'end_utc',
    'wall_s',
    'verdict',
    'resources',
    'key',
    'reused_from',
    'note',
)
LOAD_COLUMNS = ('utc', 'load1', 'ram_used_mib', 'gpu_used_mib', 'gpu_apps_mib')


@dataclass(frozen=True)
class LegResult:
    """What one leg did. ``note`` says why for every verdict but PASS."""

    leg: str
    verdict: Verdict
    start: dt.datetime
    end: dt.datetime
    rc: int | None = None
    note: str = ''
    resources: str = ''
    key: str = ''
    reused_from: str = ''

    @property
    def wall_s(self) -> int:
        """Whole seconds between start and end."""
        return round((self.end - self.start).total_seconds())


#: pytest-split durations of the sharded test leg (scripts/release/test-shards.sh).
DURATIONS_DIR = '.test-matrix/durations'


def leg_env(
    base: dict[str, str],
    leg_id: str,
    out: Path,
    run_id: str,
    cards: tuple[str, ...],
    uuids: dict[str, str],
    shards: int,
    kinds: tuple[str, ...] = (),
) -> dict[str, str]:
    """The environment one leg runs with: the run's identity, its artefact dir, its GPU grant.

    ``cards`` has one entry per granted slot and ``kinds`` its kind (``own`` or ``lazy``; empty
    means every slot is own). ``OT_ARTIFACTS_DIR`` is the root
    ``scripts/lib/artifacts-dir.sh`` reads, so the runners write JUnit and logs under the run
    dir instead of ``/tmp`` (KR-P002). CUDA numbers cards by speed unless told otherwise, so
    ``CUDA_DEVICE_ORDER=PCI_BUS_ID`` keeps an index meaning the card ``nvidia-smi`` shows.
    """
    env = dict(
        base,
        OT_PIPELINE_LEG=leg_id,
        OT_PIPELINE_OUT=str(out),
        OT_PIPELINE_RUN_ID=run_id,
        OT_ARTIFACTS_DIR=str(out / 'artifacts' / leg_id),
        OT_PIPELINE_GPU_CARDS=' '.join(dict.fromkeys(cards)),
        CUDA_DEVICE_ORDER='PCI_BUS_ID',
    )
    # One card: a one-slot grant, or every slot of one card (``gpu:card``) for an unsharded leg.
    if len(cards) == 1 or (not shards and len(set(cards)) == 1):
        env.update(TEST_GPU_DEVICE_ID=cards[0], GPU_DEVICE_ID=cards[0])
        if cards[0] in uuids:
            env['OT_HELM_GPU_UUID'] = uuids[cards[0]]
    if shards:
        env.update(
            OT_TEST_SHARDS=str(shards),
            OT_TEST_SHARD_CARDS=' '.join(cards),
            OT_TEST_SHARD_KINDS=' '.join(kinds or ('own',) * len(cards)),
            OT_TEST_DURATIONS_DIR=DURATIONS_DIR,
        )
    return env


def utcnow() -> dt.datetime:
    """The current time, UTC, timezone-aware."""
    return dt.datetime.now(dt.UTC)


def _stamp(when: dt.datetime) -> str:
    return when.strftime('%Y-%m-%dT%H:%M:%SZ')


def interpret(contract: str, rc: int) -> tuple[Verdict, str]:
    """Read an exit code by the leg's contract.

    ``standard``: 0 pass, 3 blocked, 4 operator abort, 5 not measured, 70 harness failed, other
    fail. ``smoke``: 0 pass, 4 not measured, anything else fail.
    """
    if rc == 0:
        return Verdict.PASS, ''
    if contract == 'smoke' and rc == 4:
        return Verdict.SKIP, 'NOT MEASURED (smoke exit 4)'
    if contract == 'standard':
        named = {
            3: (Verdict.BLOCKED, 'precondition unmet inside the leg (exit 3)'),
            4: (Verdict.ABORT, 'the leg reported an operator abort (exit 4)'),
            5: (Verdict.SKIP, 'NOT MEASURED (exit 5)'),
        }
        if rc in named:
            return named[rc]
    if rc == EXIT_HARNESS:
        return Verdict.FAIL, 'HARNESS FAILED: the runner broke, so no test verdict exists (exit 70)'
    return Verdict.FAIL, f'exit {rc}'


def argv_for(command: str, cores: tuple[int, ...] | None) -> list[str]:
    """``bash -c <command>``, under ``taskset -c`` when the leg is pinned to cores."""
    argv = ['bash', '-c', command]
    if cores:
        return ['taskset', '-c', ','.join(str(c) for c in cores), *argv]
    return argv


async def _stop(proc: asyncio.subprocess.Process, grace_s: float) -> str:
    """SIGTERM the leg's process group and wait up to ``grace_s`` for it; never SIGKILL."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), grace_s)
    except TimeoutError:
        return (
            f'process group {proc.pid} still running {grace_s:.0f} s after SIGTERM; left for the '
            'operator to stop (never SIGKILL)'
        )
    return 'stopped with SIGTERM'


async def run_leg(
    leg: Leg,
    command: str,
    log_path: Path,
    *,
    env: dict[str, str],
    cores: tuple[int, ...] | None = None,
    grace_s: float = 120.0,
    resources: str = '',
) -> LegResult:
    """Run one leg to its verdict. Cancellation stops the leg (SIGTERM) and re-raises."""
    start = utcnow()
    with log_path.open('wb') as log:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv_for(command, cores),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=log,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
        except OSError as exc:
            note = f'HARNESS FAILED: the leg could not be started ({exc})'
            return LegResult(leg.id, Verdict.FAIL, start, utcnow(), None, note, resources)
        try:
            rc = await asyncio.wait_for(proc.wait(), leg.timeout_s)
        except TimeoutError:
            how = await _stop(proc, grace_s)
            note = f'TIMED OUT after {leg.timeout_s} s; {how}'
            return LegResult(leg.id, Verdict.FAIL, start, utcnow(), None, note, resources)
        except asyncio.CancelledError:
            # Stop the leg, then let the cancellation propagate: TaskGroup relies on it
            # (docs.python.org/3/library/asyncio-task.html#task-cancellation). The scheduler
            # records the ABORT.
            await asyncio.shield(_stop(proc, grace_s))
            raise
    verdict, note = interpret(leg.contract, rc)
    if verdict is not Verdict.PASS and log_path.stat().st_size == 0:
        # A leg that dies before it prints (defect D-023) must still say why in its own log.
        with log_path.open('a', encoding='utf-8') as fh:
            fh.write(f'ot-pipeline: leg {leg.id} exited {rc} with no output: {note}\n')
    return LegResult(leg.id, verdict, start, utcnow(), rc, note, resources)


def timeline_row(result: LegResult) -> str:
    """One ``timeline.tsv`` line (no newline)."""
    return '\t'.join(
        (
            result.leg,
            _stamp(result.start),
            _stamp(result.end),
            str(result.wall_s),
            str(result.verdict),
            result.resources,
            result.key,
            result.reused_from,
            ' '.join(result.note.split()),
        )
    )


def status_row(result: LegResult, commit: str) -> str:
    """One ``status.tsv`` line in test-matrix's 4 columns; a REUSED leg is PASS plus a 5th."""
    if result.verdict is Verdict.REUSED:
        return f'{result.leg}\tPASS\t{commit}\t{result.wall_s}\treused_from={result.reused_from}'
    return f'{result.leg}\t{result.verdict}\t{commit}\t{result.wall_s}'


def append_line(path: Path, line: str) -> None:
    """Append one line, so a crashed run still leaves every finished leg's row."""
    with path.open('a', encoding='utf-8') as fh:
        fh.write(line + '\n')


def exit_code(results: Iterable[LegResult]) -> int:
    """The run's exit code (the test-matrix contract): fail 1, abort 4, blocked 3, not measured 5."""
    verdicts = {r.verdict for r in results}
    for verdict, code in (
        (Verdict.FAIL, 1),
        (Verdict.ABORT, 4),
        (Verdict.BLOCKED, 3),
        (Verdict.SKIP, 5),
        (Verdict.NOT_RUN, 5),
    ):
        if verdict in verdicts:
            return code
    return 0


def _ram_used_mib() -> str:
    fields: dict[str, int] = {}
    for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
        name, _, rest = line.partition(':')
        fields[name] = int(rest.split()[0]) if rest.split() else 0
    return str((fields.get('MemTotal', 0) - fields.get('MemAvailable', 0)) // 1024)


async def _nvidia_smi(*query: str) -> str:
    """One bounded ``nvidia-smi`` query as ``a:b;c:d``, or ``-`` when there is no answer."""
    try:
        proc = await asyncio.create_subprocess_exec(
            'nvidia-smi',
            *query,
            '--format=csv,noheader,nounits',
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return '-'
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 10)
    except TimeoutError:
        await _stop(proc, 5)
        return '-'
    rows = [':'.join(p.strip() for p in line.split(',')) for line in out.decode().splitlines()]
    return ';'.join(rows) or '-'


async def sample_load(path: Path, interval_s: float) -> None:
    """Append a ``load.tsv`` row every ``interval_s`` until cancelled."""
    append_line(path, '\t'.join(LOAD_COLUMNS))
    while True:
        gpus = await _nvidia_smi('--query-gpu=index,memory.used')
        apps = await _nvidia_smi('--query-compute-apps=pid,used_memory')
        row = (_stamp(utcnow()), f'{os.getloadavg()[0]:.2f}', _ram_used_mib(), gpus, apps)
        append_line(path, '\t'.join(row))
        await asyncio.sleep(interval_s)
