"""The command line of ``scripts/pipeline/ot-pipeline`` (its usage text is in that file).

It selects the legs of a mode, checks the preconditions of a pinned run, owns the checkout and the
host-coordination lines for the run, and hands the legs to the scheduler. No test logic.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import fcntl
import importlib.util
import logging
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import ModuleType

from . import cache, durations, early, impact, model, preflight, runner, scenarios, scheduler
from .model import Table, Verdict
from .store import CacheStore

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
LOG = logging.getLogger('ot-pipeline')
EXIT_MISUSE, EXIT_PRECONDITION = 2, 3


def _out(text: str) -> None:
    sys.stdout.write(text + '\n')


def _git(*args: str) -> str:
    done = subprocess.run(['git', *args], cwd=REPO, capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ''


def _checkout_change(head: str) -> str | None:
    """Why the checkout is no longer the pinned clean commit, or None."""
    now = _git('rev-parse', 'HEAD')
    if now != head:
        return f'HEAD moved from {head[:12]} to {now[:12]}'
    dirty = _git('status', '--porcelain').splitlines()
    return f'{len(dirty)} path(s) changed, first {dirty[0].strip()}' if dirty else None


@contextlib.contextmanager
def _own_checkout() -> Iterator[None]:
    """Hold this checkout's safe-precommit lock for the run, so no other wrapped run starts.

    A plain `git commit` does not take that lock; it is refused at the start (its index.lock)
    and caught by the checkout check after every leg, which fails the run. Hook shards run on
    their own locks (scripts/pipeline/hooks.py), so they never meet this one.
    """
    git_dir = Path(_git('rev-parse', '--absolute-git-dir'))
    if (git_dir / 'index.lock').exists():
        raise TimeoutError(f'{git_dir}/index.lock exists: a git command is writing this checkout')
    with (git_dir / 'safe-precommit.lock').open('a') as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise TimeoutError('a safe-precommit run holds this checkout') from None
        yield


#: The release windows book GPU 1 and GPU 2; GPU 0 joins only with OT_GPU0_RELAY_REF.
DEFAULT_BOOKED = '1,2'
_GPU_QUERY = ('--query-gpu=index,uuid,memory.total', '--format=csv,noheader,nounits')
_APPS_QUERY = ('--query-compute-apps=gpu_uuid,pid,used_memory', '--format=csv,noheader,nounits')


def _gpu_slots_lib() -> ModuleType:
    """``scripts/lib/gpu_slots.py``, imported by path (scripts/lib is not a package)."""
    name = 'ot_gpu_slots'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, HERE.parent / 'lib' / 'gpu_slots.py')
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def _nvidia_smi() -> tuple[str, str]:
    """The GPU list and the compute apps, as ``gpu_slots.py`` parses them."""

    def query(args: tuple[str, ...]) -> str:
        done = subprocess.run(
            ['nvidia-smi', *args], capture_output=True, text=True, check=True, timeout=30
        )
        return done.stdout

    return query(_GPU_QUERY), query(_APPS_QUERY)


def gpu_pool(
    tracks: dict[str, model.Track],
    env: Mapping[str, str] | None = None,
    query: Callable[[], tuple[str, str]] = _nvidia_smi,
) -> scheduler.ResourcePool:
    """The run's resource pool, its GPU slots taken from the booked cards by ``gpu_slots.py``.

    ``OT_PIPELINE_GPU_SLOTS`` (``card:own[+lazy],...``) overrides the cards and slots (tests). Every
    GPU process present when the run starts counts as foreign: the stacks the legs start do
    not exist yet, and a running dev stack holds its slot. A booked GPU 0 without
    ``OT_GPU0_RELAY_REF`` raises ``CardRefusedError`` from ``require_allowed`` unchanged. GPUs
    that cannot be read give no slots, so GPU legs are NOT-RUN rather than run on a guess.

    The legs get no engine VRAM budget: each engine takes its own card's profile budget
    (``scripts/lib/gpu_slots.py`` header says why one value for every stack cannot work). The
    one exception is a shard stack in a lazy slot, which ``test-shards.sh`` gives the overrides
    ``gpu_slots.py slot-env`` prints; the pool only counts those slots.
    """
    env = dict(os.environ if env is None else env)
    env.setdefault('OT_GPU_BOOKED', DEFAULT_BOOKED)
    lib = _gpu_slots_lib()
    leg_env = {'OT_GPU_BOOKED': env['OT_GPU_BOOKED']}
    if env.get('OT_ENGINE_SLOT_MIB'):
        # The shell slot counts in the legs (test-shards.sh, the stack preflight) must agree.
        leg_env['OT_ENGINE_SLOT_MIB'] = env['OT_ENGINE_SLOT_MIB']
    override = env.get('OT_PIPELINE_GPU_SLOTS')
    if override:
        slots: dict[str, int] = {}
        lazy: dict[str, int] = {}
        for item in filter(None, override.split(',')):
            card, _, count = item.partition(':')
            own, _, extra = count.partition('+')
            lazy[card.strip()] = int(extra or 0)
            slots[card.strip()] = int(own or 1) + lazy[card.strip()]
        return scheduler.ResourcePool(tracks, slots, lazy_slots=lazy, env=leg_env)
    try:
        gpus_csv, apps_csv = query()
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning('cannot read the GPUs (%s): no GPU slots for this run', exc)
        return scheduler.ResourcePool(tracks, {}, env=leg_env)
    gpus = lib.parse_gpus(gpus_csv)
    foreign = lib.foreign_used_by_uuid(apps_csv, set())
    booked = [t.strip() for t in env['OT_GPU_BOOKED'].split(',') if t.strip()]
    cards = [lib.require_allowed(lib.find_gpu(gpus, card), env) for card in booked]
    kinds = {str(g.index): lib.layout(g, foreign.get(g.uuid, 0), env) for g in cards}
    slots = {card: len(k) for card, k in kinds.items()}
    lazy = {card: k.count(lib.LAZY) for card, k in kinds.items()}
    uuids = {str(g.index): g.uuid for g in cards}
    return scheduler.ResourcePool(tracks, slots, lazy_slots=lazy, uuids=uuids, env=leg_env)


def select_tracks(
    tracks: dict[str, model.Track], env: Mapping[str, str], exclusive: bool
) -> dict[str, model.Track]:
    """The CPU tracks this run may pin: ``OT_PIPELINE_TRACKS`` (default all), every track when exclusive."""
    wanted = [t.strip() for t in env.get('OT_PIPELINE_TRACKS', '').split(',') if t.strip()]
    if exclusive or not wanted:
        return dict(tracks)
    unknown = [t for t in wanted if t not in tracks]
    if unknown:
        raise model.TableError(
            f'OT_PIPELINE_TRACKS names unknown track(s) {", ".join(unknown)}; known: {", ".join(tracks)}'
        )
    return {name: tracks[name] for name in tracks if name in wanted}


def owner_line(cmd: str, tracks: dict[str, model.Track], stamp: str, pid: int) -> str:
    """The shared ``overlap.owner`` line: the true core sum of the tracks the run may pin."""
    cores = sum(len(t.cores) for t in tracks.values())
    return f'OT ot-pipeline {cmd} cores={cores} since {stamp} pid={pid}'


def exclusive_line(cmd: str, env: Mapping[str, str]) -> str:
    """The ``EXCLUSIVE OT <mode> until <utc>`` line; the window is ``OT_PIPELINE_EXCLUSIVE_HOURS`` (6)."""
    hours = float(env.get('OT_PIPELINE_EXCLUSIVE_HOURS', '6'))
    until = runner.utcnow() + dt.timedelta(hours=hours)
    return f'EXCLUSIVE OT {cmd} until {until:%Y-%m-%dT%H:%M:%SZ}'


#: Names or images that mark the other project's work on GPU 0.
GPU0_FOREIGN_CONTAINERS = ('tritonserver', 'b3c', 'diar-server')


def _docker_ps() -> str:
    done = subprocess.run(
        ['docker', 'ps', '--format', '{{.Names}} {{.Image}}'],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return done.stdout


def gpu0_preflight(
    env: Mapping[str, str],
    query: Callable[[], tuple[str, str]] = _nvidia_smi,
    containers: Callable[[], str] = _docker_ps,
) -> str | None:
    """Why GPU 0 must leave this run's pool, or None. Read-only: nothing is stopped or signalled.

    Only a booked GPU 0 is checked. A booked GPU 0 without ``OT_GPU0_RELAY_REF`` raises
    ``CardRefusedError`` from ``require_allowed``. Busy means a compute process on the card or a
    running container named or imaged ``tritonserver``, ``b3c`` or ``diar-server``; a failed read
    counts as busy, because an unread card is not known to be idle.
    """
    booked = {t.strip() for t in env.get('OT_GPU_BOOKED', DEFAULT_BOOKED).split(',')}
    if '0' not in booked:
        return None
    lib = _gpu_slots_lib()
    lib.require_allowed(lib.Gpu(0, '', 0), env)
    try:
        gpus_csv, apps_csv = query()
        rows = containers().lower().splitlines()
    except (OSError, subprocess.SubprocessError) as exc:
        return f'GPU 0 dropped from this run: its state could not be read ({exc})'
    uuid = next((g.uuid for g in lib.parse_gpus(gpus_csv) if g.index == 0), None)
    if uuid is None:
        return 'GPU 0 dropped from this run: the host reports no GPU 0'
    if lib.foreign_used_by_uuid(apps_csv, set()).get(uuid):
        return 'GPU 0 dropped from this run: a compute process is running on it'
    named = sorted({n for n in GPU0_FOREIGN_CONTAINERS for row in rows if n in row})
    if named:
        return f'GPU 0 dropped from this run: a {", ".join(named)} container is running'
    return None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='ot-pipeline',
        description='Run the test and release pipeline legs as one DAG (usage: scripts/pipeline/ot-pipeline).',
    )
    sub = parser.add_subparsers(dest='cmd', required=True)
    for name in ('check', 'prep', 'round'):
        run = sub.add_parser(name, help=f'run the {name} legs')
        if name == 'round':
            run.add_argument('version')
        run.add_argument('--only', default='', help='comma-separated legs (their deps are added)')
        run.add_argument('--expect-head', default='', help='refuse unless HEAD is this commit')
        run.add_argument('--no-reuse', action='store_true', help='run every leg')
        run.add_argument('--dry-run', action='store_true', help='print the legs, run nothing')
        if name == 'prep':
            run.add_argument(
                '--store-durations',
                action='store_true',
                help='make the shard runners write their pytest-split durations (leg test)',
            )
        if name != 'check':
            run.add_argument(
                '--exclusive',
                action='store_true',
                help='take heavy.lock exclusively, no nice, every track (the host is yours)',
            )
        run.add_argument('--out', type=Path, help='run dir (default .test-matrix/pipeline/...)')
        run.add_argument('--legs', type=Path, default=HERE / 'legs.toml', help=argparse.SUPPRESS)
    plan = sub.add_parser('plan', help='print the predicted timeline of a mode')
    plan.add_argument('mode', choices=model.MODES)
    plan.add_argument('--legs', type=Path, default=HERE / 'legs.toml', help=argparse.SUPPRESS)
    pre = sub.add_parser('preflight', help='the cheap checks the stack legs wait for (leg pre)')
    pre.add_argument('--legs', type=Path, default=HERE / 'legs.toml', help=argparse.SUPPRESS)
    explain = sub.add_parser('explain', help='print one leg')
    explain.add_argument('leg')
    explain.add_argument('--legs', type=Path, default=HERE / 'legs.toml', help=argparse.SUPPRESS)
    return parser


def _version_file() -> str:
    path = REPO / 'VERSION'
    return path.read_text(encoding='utf-8').strip() if path.exists() else ''


def _version(args: argparse.Namespace) -> str:
    return str(args.version) if getattr(args, 'version', None) else _version_file()


def _load(path: Path, mode: str, only: str = '') -> Table:
    """The leg table; a round gets one rehearsal leg per scenario (scenarios.py)."""
    table = model.load(path)
    if mode != 'round':
        return table
    keep = scenarios.SERIAL in [x.strip() for x in only.split(',')]
    return scenarios.expand(table, scenarios.scenario_ids(REPO), keep_serial=keep)


def _select(table: Table, mode: str, only: str) -> list[str]:
    in_mode = [leg.id for leg in table.in_mode(mode)]
    if not only:
        return in_mode
    wanted = [x.strip() for x in only.split(',') if x.strip()]
    stray = [x for x in wanted if x not in in_mode]
    if stray:
        raise model.TableError(f'not legs of mode {mode}: {", ".join(stray)}')
    return table.closure(wanted)


def _check_legs(ids: list[str]) -> list[str]:
    """The check legs the changed paths select (scripts/pipeline/impact.toml); the rest are printed."""
    chosen = impact.restrict(ids, impact.changed_paths(REPO), impact.load())
    dropped = [i for i in ids if i not in chosen]
    if dropped:
        _out(f'check: not selected by the changed paths: {", ".join(dropped)}')
    return chosen


def _leg_env(args: argparse.Namespace) -> dict[str, str]:
    """The environment every leg inherits; ``--store-durations`` adds the shard runners' switch.

    The repo's pinned scanners go first on PATH (``early.PINNED_SCANNERS``), so the scan leg and
    ``early-check`` use the pinned grype, syft, trivy and hadolint whatever else PATH holds.
    """
    extra = {'OT_TEST_STORE_DURATIONS': '1'} if getattr(args, 'store_durations', False) else {}
    return early.with_pinned_scanners({**os.environ, **extra})


def _preconditions(args: argparse.Namespace, head: str, version: str) -> str | None:
    """Why a prep or round run may not start, or None (check runs on any tree)."""
    if args.cmd == 'check':
        return None
    if not args.expect_head:
        return f'{args.cmd} needs --expect-head <sha>: the run pins one commit'
    expected = _git('rev-parse', '--verify', '--quiet', f'{args.expect_head}^{{commit}}')
    if expected != head:
        return f'--expect-head {args.expect_head} is not HEAD ({head}); nothing was run'
    if _git('status', '--porcelain'):
        return 'the working tree is dirty, so the legs would not test the pinned commit'
    if args.cmd == 'round' and _version_file() != version:
        return f'VERSION is not {version}: bump it before the round'
    return None


def _measured(table: Table) -> Table:
    """``table`` with each leg's ``expected_s`` replaced by the median of its last runs.

    The order legs start in (critical path first) and the plan both rank by ``expected_s``, so a
    stale guess in ``legs.toml`` or ``hooks.py`` must not outlive the first measured run.
    """
    return durations.apply(table, durations.default_path(REPO))


def _preflight(args: argparse.Namespace) -> int:
    return preflight.report(preflight.run_all(REPO, args.legs))


def _plan(args: argparse.Namespace) -> int:
    table = _measured(_load(args.legs, args.mode))
    ids = [leg.id for leg in table.in_mode(args.mode)]
    pool = gpu_pool(table.tracks)
    slots = pool.gpu_total
    rows = scheduler.simulate(table, ids, pool)
    width = max((len(r[0]) for r in rows), default=3)
    _out(f'{"leg":<{width}} {"start_s":>8} {"end_s":>8}  resources / reason')
    for leg_id, start, end, what in sorted(rows, key=lambda r: (r[1], r[0])):
        _out(f'{leg_id:<{width}} {start:>8} {end:>8}  {what}')
    wall = max((end for _, _, end, _ in rows), default=0)
    _out(f'predicted wall: {wall} s ({wall / 60:.0f} min), GPU slots {slots}')
    return 0


def _explain(args: argparse.Namespace) -> int:
    table = model.load(args.legs)
    leg = table.legs.get(args.leg)
    if leg is None:
        LOG.error('unknown leg %s', args.leg)
        return EXIT_MISUSE
    for name, value in vars(leg).items():
        _out(f'{name:<12} {value}')
    _out(f'{"dependents":<12} {[x.id for x in table.legs.values() if leg.id in x.deps]}')
    return 0


def _dry_run(table: Table, ids: list[str], values: dict[str, str]) -> int:
    legs = [table.legs[i] for i in ids]
    for leg in legs:
        state = f'PENDING ({leg.pending})' if leg.pending else ''
        _out(f'{leg.id:<10} cpu:{leg.cpu} {" ".join(leg.resources)} {state}')
        _out(f'           {leg.expand(values)}')
    return 0


def _verdict_text(mode: str, results: list[runner.LegResult], code: int) -> str:
    counts: dict[str, int] = {}
    for r in results:
        counts[str(r.verdict)] = counts.get(str(r.verdict), 0) + 1
    head = {0: 'PASS', 1: 'FAIL', 3: 'BLOCKED', 4: 'ABORT', 5: 'NOT MEASURED'}[code]
    lines = [f'{head} ({mode}): ' + ', '.join(f'{v} {n}' for v, n in sorted(counts.items()))]
    if mode == 'check':
        lines.append('ADVISORY: check mode is never evidence and writes no result record.')
    lines += [f'  {r.leg}: {r.verdict} {r.note}' for r in results if r.note]
    return '\n'.join(lines) + '\n'


async def _execute(sched: scheduler.Scheduler, out: Path) -> list[runner.LegResult]:
    loop = asyncio.get_running_loop()
    main = asyncio.current_task()
    if main is not None:
        loop.add_signal_handler(signal.SIGTERM, main.cancel)
    interval = float(os.environ.get('OT_PIPELINE_LOAD_INTERVAL_S', '30'))
    sampler = asyncio.create_task(runner.sample_load(out / 'load.tsv', interval))
    try:
        return await sched.run()
    finally:
        sampler.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sampler


def _reuse_alarms(args: argparse.Namespace, results: list[runner.LegResult]) -> list[str]:
    """Under ``--no-reuse`` a REUSED row is a defect: every leg must have run on this tree."""
    if not args.no_reuse:
        return []
    return [
        f'{r.leg}: REUSED from {r.reused_from} in a --no-reuse run, so it ran nothing'
        for r in results
        if r.verdict is Verdict.REUSED
    ]


def _run(args: argparse.Namespace) -> int:
    table = _measured(_load(args.legs, args.cmd, args.only))
    ids = _select(table, args.cmd, args.only)
    ids = _check_legs(ids) if args.cmd == 'check' and not args.only else ids
    if not ids:
        _out('check: nothing changed against the base, no leg selected')
        return 0
    head = _git('rev-parse', 'HEAD') or 'unknown'
    clean = not _git('status', '--porcelain')
    version = _version(args)
    values = {'version': version, 'head': head}
    dupes = model.duplicate_commands([table.legs[i] for i in ids], values)
    if dupes:
        for line in dupes:
            LOG.error('a command line appears twice: %s', line)
        return EXIT_MISUSE
    if args.dry_run:
        return _dry_run(table, ids, values)
    why = _preconditions(args, head, version)
    if why:
        LOG.error('%s', why)
        return EXIT_PRECONDITION
    stamp = runner.utcnow().strftime('%Y%m%dT%H%M%SZ')
    out = args.out or REPO / '.test-matrix' / 'pipeline' / f'{stamp}-{args.cmd}'
    env = _leg_env(args)
    ctx = scheduler.RunContext(
        out=out,
        values=values,
        env=env,
        commit=head if clean else f'{head}-dirty',
        clean=clean,
        max_load=float(os.environ.get('RELEASE_TEST_MAX_LOAD', '40')),
        checkout=None if args.cmd == 'check' else lambda: _checkout_change(head),
    )
    coord_dir = os.environ.get('OT_HOST_COORD_DIR', str(Path.home() / 'host-coord'))
    coord = scheduler.HostCoord(Path(coord_dir) if coord_dir else None)
    heavy = args.cmd != 'check'
    exclusive = bool(getattr(args, 'exclusive', False))
    try:
        tracks = select_tracks(table.tracks, env, exclusive)
        stray = sorted(
            {i for i in ids if table.legs[i].track and table.legs[i].track not in tracks}
        )
        if stray:
            raise model.TableError(
                f'legs {", ".join(stray)} need a track outside OT_PIPELINE_TRACKS'
            )
        gpu0_note = gpu0_preflight(env) if heavy else None
        if gpu0_note:
            booked = [t.strip() for t in env.get('OT_GPU_BOOKED', DEFAULT_BOOKED).split(',')]
            env['OT_GPU_BOOKED'] = ','.join(t for t in booked if t and t != '0')
        pool = gpu_pool(tracks, env)
    except (model.TableError, _gpu_slots_lib().CardRefusedError) as exc:
        LOG.error('%s', exc)
        return EXIT_MISUSE
    results_store = cache.Store(cache.default_store_root(REPO))
    store = CacheStore(
        REPO, results_store, mode=args.cmd, run_dir=out, version=version, reuse=not args.no_reuse
    )
    sched = scheduler.Scheduler(table, ids, pool, ctx, coord=coord, store=store)
    owner = (
        exclusive_line(args.cmd, env)
        if exclusive
        else owner_line(args.cmd, tracks, stamp, os.getpid())
    )
    wait_s = float(os.environ.get('OT_PIPELINE_LOCK_WAIT_S', '3600'))
    lock = coord.exclusive_lock(wait_s) if exclusive else coord.shared_lock(wait_s)
    try:
        with (
            lock if heavy else contextlib.nullcontext(),
            _own_checkout() if heavy else contextlib.nullcontext(),
        ):
            if heavy:
                if not exclusive:
                    os.nice(19)
                coord.add(owner)
            # A racily clean index makes each hook's `git diff` re-hash the tree (`git help
            # update-index`), and hook legs on their own locks leave it alone: refresh it here,
            # before they fan out. A failure only costs time.
            _git('update-index', '-q', '--refresh')
            try:
                results = asyncio.run(_execute(sched, out))
            except (KeyboardInterrupt, asyncio.CancelledError):
                results = list(sched.results.values())
            finally:
                if heavy:
                    coord.remove(owner)
    except TimeoutError as exc:
        LOG.error('refusing to start: %s', exc)
        return EXIT_PRECONDITION
    durations.record(durations.default_path(REPO), args.cmd, results)
    # The tripwire runs here, not behind store.record: the scheduler records only a PASS, and a
    # PASS never trips it. A red verdict on a key a stored PASS holds means the key misses an input.
    alarms = [
        f'{alarm}; this run: {out}'
        for r in results
        if r.key
        and r.verdict not in (Verdict.PASS, Verdict.REUSED)
        and (alarm := cache.tripwire(results_store, r.key, str(r.verdict)))
    ]
    alarms += _reuse_alarms(args, results)
    code = 1 if alarms else runner.exit_code(results)
    text = _verdict_text(args.cmd, results, code) + ''.join(f'{a}\n' for a in alarms)
    text += f'{gpu0_note}\n' if gpu0_note else ''
    (out / 'verdict.txt').write_text(text, encoding='utf-8')
    sys.stderr.write(text + f'Run dir: {out}\n')
    return code


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and run it."""
    logging.basicConfig(level=logging.INFO, format='ot-pipeline: %(message)s')
    args = _parser().parse_args(argv)
    try:
        if args.cmd == 'plan':
            return _plan(args)
        if args.cmd == 'explain':
            return _explain(args)
        if args.cmd == 'preflight':
            return _preflight(args)
        return _run(args)
    except model.TableError as exc:
        LOG.error('%s', exc)
        return EXIT_MISUSE
