"""The skeleton every tool or programme session shares: worktree, preflight, stack, tool, record, teardown.

A leg supplies a ``ToolPlan`` (its steps and outputs); this module wraps it. The result of a session is
the tool's own report plus an ``ot-paper-aux/v1`` record (``aux_record.py``) with the identity, the
preflight verdict, the commands with their exit codes and the digests of every output. The record is the
first step of the teardown, so a failed tool is recorded too, and the stack is always stopped.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bench_identity import extended_identity
from bench_parallel import gpu_telemetry as gt

from paper_bench import aux_record, hostcheck, plan, run, schedule
from paper_bench.steps import Context, Runner, Step, StepError
from paper_bench.systems import REPO, SYSTEMS, SystemSpec, main_checkout

ENGINE_HTTP_PORT = 8710
ENGINE_GRPC_PORT = 8711


@dataclass(frozen=True, slots=True)
class Where:
    """The system, the directories and the options a leg builder works with."""

    spec: SystemSpec
    worktree: Path
    raw: Path
    bin_dir: Path
    opts: run.Options
    window: str


@dataclass(slots=True)
class ToolPlan:
    """What one leg runs and what it leaves behind."""

    steps: list[Step] = field(default_factory=list)
    #: ``(name, raw path, copy the aggregate into git)`` of each output.
    outputs: list[tuple[str, Path, bool]] = field(default_factory=list)
    #: Binaries of the engine's bench crate the leg needs (checked before the stack starts).
    binaries: tuple[str, ...] = ()
    #: Whether the leg runs against a fresh stack (components and the determinism check use the card).
    stack: bool = True
    #: Whether the stack's engine address is needed (live and load tools).
    engine_address: bool = False


def bin_check(bin_dir: Path, names: tuple[str, ...]) -> Step:
    """Refuse to start while a needed binary is missing; say how to build it."""

    def check(_: Context) -> None:
        missing = [n for n in names if not (bin_dir / n).is_file()]
        if missing:
            raise StepError(
                f'{", ".join(missing)} not found in {bin_dir}: build them outside the window with '
                '`cargo build --release -p ot-engine-bench` in <paper-v080>/engine '
                '(CARGO_TARGET_DIR per lane; --engine-bin-dir names the directory)'
            )

    return Step('engine-bench-binaries', call=check)


def container_ip(container: str, run: Callable[..., Any] = subprocess.run) -> str:
    """The address of a container on its compose network (reachable from the host on Linux)."""
    done = run(
        [
            'docker',
            'inspect',
            '-f',
            '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}',
            container,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    address = str(done.stdout).strip()
    if not address:
        raise StepError(f'{container} has no address on a compose network')
    return address


def _engine_ip(ctx: Context) -> None:
    ctx['engine_ip'] = container_ip(ctx['engine_container'])


def engine_address_steps(spec: SystemSpec) -> list[Step]:
    """Capture the engine container, its address on the compose network and the backend URL."""
    cli = (sys.executable, str(plan.BENCH / 'paper_benchmark.py'))
    return [
        plan.engine_container_step(spec),
        Step('engine-address', call=_engine_ip),
        Step(
            'api-url', (*cli, 'api-url'), env=plan.stack_env(spec), capture='api_url', timeout_s=120
        ),
    ]


def stack_files(worktree: Path, spec: SystemSpec) -> tuple[Path, Path]:
    """``(internal secret, live private key)`` of the fresh stack (``opentr.sh`` writes both)."""
    base = worktree / '.fresh' / spec.fresh_name / 'engine'
    return base / 'ot_engine_internal_secret', base / 'ot_live_token_key'


def mint_flags(key: Path) -> tuple[str, ...]:
    """Sign live tokens locally and connect to the engine's own listener."""
    return (
        '--mint',
        'local',
        '--key',
        str(key),
        '--ws-url',
        f'ws://{{engine_ip}}:{ENGINE_HTTP_PORT}/v1/live',
    )


def _record_step(
    spec: SystemSpec,
    leg: str,
    tool: ToolPlan,
    opts: run.Options,
    runner: Runner,
    shared: dict[str, Any],
    docs: Path,
    worktree: Path,
) -> Step:
    def write(_: Context) -> None:
        samples = sorted(
            (s for sampler in runner.samplers for s in sampler.samples), key=lambda s: s.timestamp
        )
        telemetry = (
            gt.summarize_window(samples, samples[0].timestamp, samples[-1].timestamp)
            if samples
            else {}
        )
        identity = extended_identity(opts.gpu, spec.project if tool.stack else None)
        commands = [
            {'name': s.name, 'argv': list(s.argv), 'exit_code': runner.exit_codes.get(s.name)}
            for s in tool.steps
            if s.argv
        ]
        doc = {
            'schema': aux_record.AUX_SCHEMA,
            'leg': leg,
            'window_id': opts.window_id,
            'system': {
                'id': spec.id,
                'code_commit': run.code_commit(worktree, False),
                'freeze_tag': opts.freeze_tag,
                'images': identity.get('stack', {}).get('images', {}),
            },
            'identity': identity,
            'gpu': {
                'index': opts.gpu,
                'pci_bus_id': identity['gpu']['pci_bus_id'],
                'budget_cap_mb': None,
                'emulated': False,
            },
            'preflight': shared.get('preflight'),
            'start_utc': shared.get('start_utc', run.now()),
            'end_utc': run.now(),
            'commands': commands,
            'outputs': [
                aux_record.output(name, path, docs if committed else None)
                for name, path, committed in tool.outputs
            ],
            'telemetry': {k: v for k, v in telemetry.items() if k != 'cpu_s'},
        }
        aux_record.write_aux(docs / 'aux-0.json', doc)

    return Step('write-aux', call=write)


def run_tool_session(
    window: str,
    session: schedule.Session,
    opts: run.Options,
    out: Callable[[str], None],
    builders: dict[str, Callable[[Where], ToolPlan]],
) -> int:
    """One leg: stack up (when it needs one), the leg's steps, the aux record, stack down."""
    spec = SYSTEMS[session.system]
    main = main_checkout()
    worktree = run.worktree_of(opts, spec, main)
    leg = session.leg
    raw = (
        (opts.raw_root or main / 'benchmark' / 'results' / 'v080' / 'paper') / leg / opts.window_id
    )
    docs = (
        (opts.docs_root or REPO / 'docs' / 'results' / 'benchmarks' / 'v080' / 'paper')
        / leg
        / opts.window_id
    )
    bin_dir = opts.bin_dir or worktree / 'engine' / 'target' / 'release'
    tool = builders[leg](Where(spec, worktree, raw, bin_dir, opts, window))
    runner = Runner(opts.dry_run, out, run.sampler_factory(opts, spec))
    shared: dict[str, Any] = {}
    stack_up = [
        *plan.stack_up_steps(spec, worktree, opts.gpu),
        *(engine_address_steps(spec) if tool.engine_address else []),
    ]
    body = [
        *run.prepare_steps(spec, worktree, main, opts),
        run.preflight_step(opts, hostcheck.SHARED if session.shared else hostcheck.TIMING, shared),
        Step('session-start', call=lambda _: shared.__setitem__('start_utc', run.now())),
        *([bin_check(bin_dir, tool.binaries)] if tool.binaries else []),
        *(stack_up if tool.stack else []),
        *tool.steps,
    ]
    teardown = [
        _record_step(spec, leg, tool, opts, runner, shared, docs, worktree),
        *(plan.stack_down_steps(spec, worktree) if tool.stack else []),
        run.leftover_step(opts),
    ]
    if not session.shared:
        return int(run.execute(runner, body, teardown, out))
    with run.shared_overlap(opts, f'paper {leg}: shared leg on GPU {opts.gpu}'):
        return int(run.execute(runner, body, teardown, out))
