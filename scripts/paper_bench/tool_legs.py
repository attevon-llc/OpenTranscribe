"""The engine's own load tools as window sessions: live latency, stepped live load, playback.

Each session is the same skeleton as a timing session (worktree, preflight, fresh stack, teardown) around
one tool of the repo, run unchanged:

* ``L-live``     ``ot-live-sim run`` over AMI meetings, then ``scripts/score_live_latency.py``;
* ``L-load``     ``ot-engine-bench load run`` over scaled copies of ``docs/benchmark-corpus/load_mix_g5.json``
                 (a batch background plus live sessions), one report per step;
* ``L-playback`` ``playback_matrix.py`` builds the long video, ``scripts/playback-load-test.py`` plays
                 viewers beside a transcription.

The engine's gRPC and WebSocket ports are not published, so the tools reach the container by its address
on the compose network. Live tokens are signed locally with the stack's own live key (``--mint local``):
the API route would need a CSRF header the Rust tools cannot send (``backend/app/middleware/csrf.py``
demands ``X-CSRF-Token`` for any request carrying the access cookie). The result of a session is the
tool's own report plus an ``ot-paper-aux/v1`` record with the identity, the preflight verdict and the
digests (``aux_record.py``).
"""

from __future__ import annotations

import copy
import json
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
from paper_bench.systems import CORPUS_DIR, NAS_ROOT, REPO, SYSTEMS, SystemSpec, main_checkout

ENGINE_HTTP_PORT = 8710
ENGINE_GRPC_PORT = 8711
LIVE_MANIFEST = 'parity_ami_test16.json'
LIVE_ENGINES = 'nvidia_streaming,parakeet,whisper'
LIVE_SESSIONS = 12
LIVE_STAGGER_S = 20
LIVE_MAX_SECONDS = 300
LOAD_MIX = CORPUS_DIR / 'load_mix_g5.json'
#: Fractions of the mix's live sessions, one report each: the load steps of figure F3-6.
LOAD_STEPS = (0.25, 0.5, 1.0)
LOAD_SECONDS = 300
LOAD_GRACE_S = 120
#: ``engine.playback.max_sessions`` default (engine/config/defaults.toml); the test must be told it.
PLAYBACK_SESSIONS = 2
PLAYBACK_TRANSCRIBE = NAS_ROOT / 'ami' / 'audio' / 'ES2004a.Mix-Headset.wav'
PLAYBACK_VIDEO_ROW = 'load_long.avi'


@dataclass(frozen=True, slots=True)
class Where:
    """The system and the directories a tool leg works with."""

    spec: SystemSpec
    worktree: Path
    raw: Path
    bin_dir: Path


@dataclass(slots=True)
class ToolPlan:
    """What one tool leg runs and what it leaves behind."""

    steps: list[Step] = field(default_factory=list)
    #: ``(name, raw path, copy the aggregate into git)`` of each output.
    outputs: list[tuple[str, Path, bool]] = field(default_factory=list)


def scaled_mix(
    base: dict[str, Any], factor: float, corpus_dir: Path = CORPUS_DIR
) -> dict[str, Any]:
    """A copy of a load mix with ``factor`` times the live sessions (at least 1) and absolute manifests."""
    mix = copy.deepcopy(base)
    mix['name'] = f'{base["name"]}-x{factor:g}'
    for corpus in mix.get('batch', {}).get('corpora', []):
        corpus['manifest'] = str(corpus_dir / corpus['manifest'])
    for entry in mix.get('live', []):
        entry['sessions'] = max(1, round(entry['sessions'] * factor))
        entry['corpus']['manifest'] = str(corpus_dir / entry['corpus']['manifest'])
    return mix


def _write_mix(path: Path, factor: float) -> Step:
    def write(_: Context) -> None:
        mix = scaled_mix(json.loads(LOAD_MIX.read_text(encoding='utf-8')), factor)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(mix, indent=2) + '\n', encoding='utf-8')

    return Step(f'write-mix-{path.stem}', call=write)


def _bin_check(bin_dir: Path, names: tuple[str, ...]) -> Step:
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
    address = done.stdout.strip()
    if not address:
        raise StepError(f'{container} has no address on a compose network')
    return address


def _engine_ip(ctx: Context) -> None:
    ctx['engine_ip'] = container_ip(ctx['engine_container'])


def _engine_address_steps(spec: SystemSpec) -> list[Step]:
    """Capture the engine container, its address on the compose network and the backend URL."""
    cli = (sys.executable, str(plan.SCRIPTS / 'paper_benchmark.py'))
    return [
        plan.engine_container_step(spec),
        Step('engine-address', call=_engine_ip),
        Step(
            'api-url', (*cli, 'api-url'), env=plan.stack_env(spec), capture='api_url', timeout_s=120
        ),
    ]


def _stack_files(worktree: Path, spec: SystemSpec) -> tuple[Path, Path]:
    """``(internal secret, live private key)`` of the fresh stack (``opentr.sh`` writes both)."""
    base = worktree / '.fresh' / spec.fresh_name / 'engine'
    return base / 'ot_engine_internal_secret', base / 'ot_live_token_key'


def _mint_flags(key: Path) -> tuple[str, ...]:
    return (
        '--mint',
        'local',
        '--key',
        str(key),
        '--ws-url',
        f'ws://{{engine_ip}}:{ENGINE_HTTP_PORT}/v1/live',
    )


def live_plan(where: Where) -> ToolPlan:
    """F3-5: first-word latency of simulated live streams, scored by ``score_live_latency.py``."""
    _, key = _stack_files(where.worktree, where.spec)
    run_log, report = where.raw / 'live-run.jsonl', where.raw / 'live-latency.json'
    return ToolPlan(
        steps=[
            Step(
                'live-sim',
                (
                    str(where.bin_dir / 'ot-live-sim'),
                    'run',
                    '--corpus',
                    str(CORPUS_DIR / LIVE_MANIFEST),
                    '--audio-root',
                    str(NAS_ROOT),
                    '--seed',
                    '1',
                    '--sessions',
                    str(LIVE_SESSIONS),
                    '--stagger-s',
                    str(LIVE_STAGGER_S),
                    '--engines',
                    LIVE_ENGINES,
                    *_mint_flags(key),
                    '--max-seconds',
                    str(LIVE_MAX_SECONDS),
                    '--out',
                    str(run_log),
                ),
                timeout_s=LIVE_SESSIONS * LIVE_STAGGER_S + LIVE_MAX_SECONDS + 600,
                sampled=True,
            ),
            Step(
                'score-live-latency',
                (
                    sys.executable,
                    str(REPO / 'scripts' / 'score_live_latency.py'),
                    '--run',
                    str(run_log),
                    '--out',
                    str(report),
                ),
                timeout_s=600,
            ),
        ],
        outputs=[('live-run', run_log, False), ('live-latency', report, True)],
    )


def load_plan(where: Where) -> ToolPlan:
    """F3-6: the g5 mix at a quarter, a half and all of its live sessions, a batch job beside them."""
    secret, key = _stack_files(where.worktree, where.spec)
    result = ToolPlan()
    for factor in LOAD_STEPS:
        tag = f'x{factor:g}'
        mix, report = where.raw / f'mix-{tag}.json', where.raw / f'load-{tag}.json'
        result.steps += [
            _write_mix(mix, factor),
            Step(
                f'load-{tag}',
                (
                    str(where.bin_dir / 'ot-engine-bench'),
                    'load',
                    'run',
                    '--mix',
                    str(mix),
                    '--seconds',
                    str(LOAD_SECONDS),
                    '--grace-s',
                    str(LOAD_GRACE_S),
                    '--grpc',
                    f'{{engine_ip}}:{ENGINE_GRPC_PORT}',
                    '--secret-file',
                    str(secret),
                    *_mint_flags(key),
                    '--out',
                    str(report),
                ),
                timeout_s=LOAD_SECONDS + LOAD_GRACE_S + 900,
                sampled=True,
                ok_codes=(0, 1),
            ),
        ]
        result.outputs.append((f'load-{tag}', report, True))
    return result


def playback_plan(where: Where) -> ToolPlan:
    """F3-7: HLS viewers beside one transcription; exit 1 (a gate failed) is a result, not an error."""
    media, report = where.raw / 'media', where.raw / 'playback.json'
    spec = where.spec
    video = media / PLAYBACK_VIDEO_ROW
    return ToolPlan(
        steps=[
            Step(
                'playback-video',
                (
                    sys.executable,
                    str(REPO / 'backend' / 'tests' / 'fixtures' / 'playback_matrix.py'),
                    '--out',
                    str(media),
                    '--rows',
                    PLAYBACK_VIDEO_ROW,
                ),
                timeout_s=1800,
            ),
            Step(
                'playback-load',
                (
                    sys.executable,
                    str(REPO / 'scripts' / 'playback-load-test.py'),
                    '--sessions',
                    str(PLAYBACK_SESSIONS),
                    '--max-sessions',
                    str(PLAYBACK_SESSIONS),
                    '--video',
                    str(video),
                    '--transcribe-file',
                    str(PLAYBACK_TRANSCRIBE),
                    '--json',
                    str(report),
                    '--base-url',
                    '{api_url}',
                ),
                env=plan.stack_env(spec),
                timeout_s=7200,
                sampled=True,
                ok_codes=(0, 1),
            ),
        ],
        outputs=[('playback', report, True)],
    )


BUILDERS: dict[str, Callable[[Where], ToolPlan]] = {
    'L-live': live_plan,
    'L-load': load_plan,
    'L-playback': playback_plan,
}
#: Binaries each leg needs from the engine's bench crate.
BINARIES = {'L-live': ('ot-live-sim',), 'L-load': ('ot-engine-bench',), 'L-playback': ()}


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
    """Write ``ot-paper-aux/v1`` (first in the teardown, so a failed tool is recorded too)."""

    def write(_: Context) -> None:
        samples = sorted(
            (s for sampler in runner.samplers for s in sampler.samples), key=lambda s: s.timestamp
        )
        telemetry = (
            gt.summarize_window(samples, samples[0].timestamp, samples[-1].timestamp)
            if samples
            else {}
        )
        identity = extended_identity(opts.gpu, spec.project)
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
                'images': identity['stack'].get('images', {}),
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


def tool_session(
    _window: str,
    session: schedule.Session,
    opts: run.Options,
    out: Callable[[str], None] = print,
) -> int:
    """One tool leg: stack up, the tool, its scorer, the aux record, stack down."""
    spec = SYSTEMS[session.system]
    main = main_checkout()
    worktree = run.worktree_of(opts, spec, main)
    leg = session.leg
    raw = (
        (opts.raw_root or main / 'benchmark' / 'results' / 'v080' / 'paper') / leg / opts.window_id
    )
    docs = (
        (opts.docs_root or REPO / 'docs' / 'benchmark-results' / 'v080' / 'paper')
        / leg
        / opts.window_id
    )
    bin_dir = opts.bin_dir or worktree / 'engine' / 'target' / 'release'
    tool = BUILDERS[leg](Where(spec, worktree, raw, bin_dir))
    runner = Runner(opts.dry_run, out, run.sampler_factory(opts, spec))
    shared: dict[str, Any] = {}
    body = [
        *run.prepare_steps(spec, worktree, main, opts),
        run.preflight_step(opts, hostcheck.TIMING, shared),
        Step('session-start', call=lambda _: shared.__setitem__('start_utc', run.now())),
        _bin_check(bin_dir, BINARIES[leg]),
        *plan.stack_up_steps(spec, worktree, opts.gpu),
        *_engine_address_steps(spec),
        *tool.steps,
    ]
    teardown = [
        _record_step(spec, leg, tool, opts, runner, shared, docs, worktree),
        *plan.stack_down_steps(spec, worktree),
        run.leftover_step(opts),
    ]
    return run.execute(runner, body, teardown, out)
