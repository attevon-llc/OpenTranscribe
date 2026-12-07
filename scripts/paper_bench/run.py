"""Run one leg end to end: preflight, stack, passes, scoring, ``ot-paper-run/v1`` files.

``accuracy_leg`` is plan section 11.0.3 (one pass over the leg's sets, scores written), ``timing_session``
is one session of an exclusive window (stack up, warm-up, timed passes, stack down). Both build their
steps first (``plan.py``), so ``dry_run`` shows the whole leg without touching a stack, a card or the
host-coordination files.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bench_identity import extended_identity
from bench_parallel import gpu_telemetry as gt

from paper_bench import hostcheck, plan, results, schedule, schema, worktrees
from paper_bench.steps import Context, Runner, Step, StepError
from paper_bench.systems import (
    ACCURACY_LEGS,
    GPU_INDEX,
    REPO,
    SYSTEMS,
    TIMING_SET,
    SystemSpec,
    main_checkout,
)


def _now() -> str:
    return datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


@dataclass(slots=True)
class Options:
    """Command-line choices shared by every leg."""

    dry_run: bool
    window_id: str
    only: tuple[str, ...] = ()
    sets: tuple[str, ...] = ()
    whisper_spelling: Path | None = None
    raw_root: Path | None = None
    docs_root: Path | None = None
    worktree_root: Path | None = None
    #: The ``.env`` copied into a v0.7.0 system's worktree (default: the main checkout's).
    env_source: Path | None = None
    freeze_tag: str | None = None
    timed_passes: int = schedule.TIMED_PASSES
    schedule_seed: int = schedule.DEFAULT_SEED
    #: Languages CTC forced alignment is switched on for during the leg (engine systems only).
    forced_alignment: tuple[str, ...] = ()
    skip_preflight: bool = False
    gpu: int = GPU_INDEX
    #: Cores a shared leg declares in ``overlap.owner`` (the host rule caps a shared job at 8).
    cores: int = 8


@dataclass(slots=True)
class _Pass:
    """State of the pass being assembled: what each group produced."""

    groups: list[plan.Group] = field(default_factory=list)
    bench_dirs: list[Path] = field(default_factory=list)
    hyp_dirs: list[Path] = field(default_factory=list)
    timing: dict[str, dict[str, int]] = field(default_factory=dict)
    start_utc: str = ''


def _worktree(opts: Options, spec: SystemSpec, main: Path) -> Path:
    return (opts.worktree_root or main / '.claude' / 'worktrees') / spec.worktree


def _code_commit(worktree: Path, dry_run: bool) -> str:
    if dry_run:
        return '<commit of the worktree>'
    return subprocess.run(
        ['git', '-C', str(worktree), 'rev-parse', 'HEAD'],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    ).stdout.strip()


def _preflight_step(opts: Options, rules: hostcheck.Rules, state: dict[str, Any]) -> Step:
    def check(_: Context) -> None:
        if hostcheck.hold_in_effect():
            raise StepError('HOLD opentranscribe is posted in overlap.owner: no heavy start now')
        obs = hostcheck.observe(opts.gpu)
        verdict = hostcheck.evaluate(obs, rules)
        state['preflight'] = {
            'ok': verdict.ok,
            'load1': obs.load1,
            'gpu_temp_c': obs.gpu_temp_c,
            'foreign_gpu_processes': obs.gpu_processes,
            'problems': verdict.problems,
        }
        if not verdict.ok and not opts.skip_preflight:
            raise StepError('preflight failed: ' + '; '.join(verdict.problems))

    return Step('preflight', call=check)


def _leftover_step(opts: Options) -> Step:
    """Print what still runs on the card after the stack is down (the owner's orphan check)."""

    def show(_: Context) -> None:
        left = hostcheck.compute_apps_text(opts.gpu)
        print(f'compute processes left on GPU {opts.gpu}: {left or "none"}')

    return Step('leftover-check', call=show)


def _sampler_factory(opts: Options, spec: SystemSpec) -> Callable[[], Any]:
    """A sampler of the card and of the system's service cgroups, built once the stack is up."""
    return lambda: gt.GpuTelemetrySampler(opts.gpu, plan.service_containers(spec))


def _alignment(opts: Options, spec: SystemSpec) -> tuple[str, ...]:
    """The alignment languages of a leg: only the engine systems have forced alignment to switch."""
    return () if spec.is_v070 else opts.forced_alignment


def _alignment_facts(opts: Options, spec: SystemSpec) -> dict[str, str]:
    languages = _alignment(opts, spec)
    return {'forced_alignment_languages': ','.join(languages)} if languages else {}


def _leg_name(leg_id: str, align_on: list[Step]) -> str:
    """A leg with alignment on is a different leg: its results never mix with the plain one's."""
    return f'{leg_id}-align' if align_on else leg_id


def _prepare_steps(spec: SystemSpec, worktree: Path, main: Path, opts: Options) -> list[Step]:
    """Create the system's worktree if missing and give a v0.7.0 system its own ``.env``."""
    steps = [worktrees.worktree_step(spec, worktree, main, opts.freeze_tag)]
    env_step = worktrees.env_file_step(spec, worktree, opts.env_source or main / '.env')
    return [*steps, *([env_step] if env_step else [])]


def _identity_steps(spec: SystemSpec, shared: dict[str, Any]) -> list[Step]:
    """Read the GPU worker's environment and refuse a system that is not what it claims."""
    return [plan.env_probe_step(spec), _verify_env_step(spec, shared)] if spec.expect_env else []


def _verify_env_step(spec: SystemSpec, state: dict[str, Any]) -> Step:
    def check(ctx: Context) -> None:
        observed = plan.parse_env_probe(ctx.get('env_probe', ''))
        state['env_effective'] = observed
        bad = plan.check_env(spec, observed)
        if bad:
            raise StepError(
                f'system {spec.id} is not what it claims ({"; ".join(bad)}); set it in the '
                "worktree's .env or the matching admin setting and start again"
            )

    return Step('verify-env', call=check)


def _provenance_step(spec: SystemSpec, hyp_dir: Path) -> Step:
    def check(_: Context) -> None:
        if spec.diarization_provider is None:
            return
        for path in sorted(hyp_dir.glob('*.json')):
            meta = json.loads(path.read_text(encoding='utf-8')).get('system_meta', {})
            got = meta.get('diarization_provider')
            if got != spec.diarization_provider:
                raise StepError(
                    f'{path.name}: diarization_provider {got!r}, system {spec.id} needs '
                    f'{spec.diarization_provider!r}; the run is void'
                )

    return Step(f'provenance-{hyp_dir.parent.name}', call=check)


def _timing_step(group_state: _Pass, bench_dir: Path) -> Step:
    def fetch(ctx: Context) -> None:
        metrics = json.loads((bench_dir / 'metrics.json').read_text(encoding='utf-8'))
        uuids = [f['uuid'] for f in metrics.get('files', []) if f.get('status') == 'completed']
        group_state.timing.update(
            results.fetch_pipeline_timing(ctx['db_container'], uuids, subprocess.run)
        )

    return Step(f'pipeline-timing-{bench_dir.parent.name}', call=fetch)


def _corpus_step(path: Path, group: plan.Group, order: tuple[str, ...] = ()) -> Step:
    return Step(
        f'write-corpus-{path.parent.name}',
        call=lambda _: plan.write_corpus(path, plan.corpus_for(group, order or None)),
    )


def _group_steps(
    spec: SystemSpec,
    group: plan.Group,
    paths: plan.LegPaths,
    opts: Options,
    main: Path,
    commit: str,
    state: _Pass,
    *,
    order: tuple[str, ...] = (),
    score: bool,
    label: str,
) -> list[Step]:
    gdir = paths.group(group.set_name, group.dataset)
    corpus, bench, hyp = gdir / 'corpus.json', gdir / 'bench', gdir / 'hyp'
    refs = paths.raw / 'refs'
    total = sum(e['duration_s'] for e in group.entries)
    audio = plan.dataset_spec(group.dataset, main).audio_root
    state.groups.append(group)
    state.bench_dirs.append(bench)
    state.hyp_dirs.append(hyp)
    steps = [_corpus_step(corpus, group, order)]
    if score:
        steps += plan.refs_steps(group, refs, main)
    steps += [
        plan.bench_step(spec, corpus, audio, bench, label=label, total_audio_s=total, gpu=opts.gpu),
        plan.export_step(spec, corpus, bench, hyp, commit),
        _provenance_step(spec, hyp),
        _timing_step(state, bench),
        plan.cleanup_step(spec, bench / 'metrics.json'),
    ]
    if score:
        steps += plan.score_steps(spec, group, hyp, refs, paths, main, opts.whisper_spelling)
    return steps


def _assemble_step(
    spec: SystemSpec,
    leg: str,
    kind: str,
    index: int,
    seed: int | None,
    order: tuple[str, ...],
    paths: plan.LegPaths,
    opts: Options,
    runner: Runner,
    state: _Pass,
    shared: dict[str, Any],
    worktree: Path,
) -> Step:
    def assemble(_: Context) -> None:
        samples = sorted(
            (s for sampler in runner.samplers for s in sampler.samples), key=lambda s: s.timestamp
        )
        files: list[dict[str, Any]] = []
        for group, bench in zip(state.groups, state.bench_dirs, strict=True):
            metrics = json.loads((bench / 'metrics.json').read_text(encoding='utf-8'))
            files += results.build_files(
                metrics, [plan.corpus_for(group)], state.hyp_dirs, samples, state.timing
            )
        peaks = {k: v for sampler in runner.samplers for k, v in sampler.memory_peaks_mib().items()}
        for row in files:
            row['rss_peak_mib'] = peaks
        raw_csv = paths.raw / f'sampler_{index}.csv'
        digest = results.write_sampler_csv(raw_csv, samples) if samples else None
        identity = extended_identity(opts.gpu, spec.project)
        pci = identity['gpu']['pci_bus_id']
        doc = {
            'schema': schema.RUN_SCHEMA,
            'leg': leg,
            'window_id': opts.window_id,
            'pass': {
                'index': index,
                'kind': kind,
                'order_seed': seed,
                'order': list(order),
                'start_utc': state.start_utc,
                'end_utc': _now(),
            },
            'system': {
                'id': spec.id,
                'code_commit': _code_commit(worktree, False),
                'freeze_tag': opts.freeze_tag,
                'images': identity['stack'].get('images', {}),
                'env_effective': {
                    **shared.get('env_effective', {}),
                    **_alignment_facts(opts, spec),
                },
            },
            'identity': identity,
            'gpu': {'index': opts.gpu, 'pci_bus_id': pci, 'budget_cap_mb': None, 'emulated': False},
            'preflight': shared.get('preflight'),
            'files': files,
            'raw': {'dir': str(paths.raw), 'sampler_csv_sha256': digest},
        }
        schema.write_run(paths.docs / opts.window_id / f'run-{index}.json', doc)

    return Step(f'write-run-{index}', call=assemble)


def accuracy_leg(leg_id: str, opts: Options, out: Callable[[str], None] = print) -> int:
    """One accuracy leg: every set of the leg once, scored. Returns the process exit code."""
    leg = ACCURACY_LEGS[leg_id]
    spec = SYSTEMS[leg.system]
    align_on, align_off = plan.alignment_steps(spec, _alignment(opts, spec))
    leg_id = _leg_name(leg_id, align_on)
    main = main_checkout()
    worktree = _worktree(opts, spec, main)
    paths = plan.LegPaths(
        (opts.raw_root or main / 'benchmark' / 'results' / 'v080' / 'paper')
        / leg_id
        / opts.window_id,
        (opts.docs_root or REPO / 'docs' / 'benchmark-results' / 'v080' / 'paper') / leg_id,
    )
    groups: list[plan.Group] = []
    for set_name in opts.sets or leg.sets:
        wanted = [
            r
            for r in opts.only
            if r in {e['recording_id'] for e in plan.load_manifest(set_name)['files']}
        ]
        if opts.only and not wanted:
            continue
        groups += plan.groups_of(set_name, wanted)
    if not groups:
        out('no recordings selected')
        return 2
    runner = Runner(opts.dry_run, out, _sampler_factory(opts, spec))
    state, shared = _Pass(start_utc=_now()), {}
    commit = _code_commit(worktree, opts.dry_run)
    body: list[Step] = [
        *_prepare_steps(spec, worktree, main, opts),
        _preflight_step(opts, hostcheck.SHARED, shared),
        *plan.stack_up_steps(spec, worktree, opts.gpu),
        *_identity_steps(spec, shared),
        *align_on,
    ]
    for group in groups:
        body += _group_steps(
            spec,
            group,
            paths,
            opts,
            main,
            commit,
            state,
            score=True,
            label=f'{leg_id}-{opts.window_id}',
        )
    body.append(
        _assemble_step(
            spec,
            leg_id,
            'accuracy',
            0,
            None,
            tuple(plan.all_recordings(groups)),
            paths,
            opts,
            runner,
            state,
            shared,
            worktree,
        )
    )
    teardown = [*align_off, *plan.stack_down_steps(spec, worktree), _leftover_step(opts)]
    line = hostcheck.overlap_line(
        f'paper {leg_id}: accuracy leg on GPU {opts.gpu}', opts.cores, _now()
    )
    if not opts.dry_run:
        hostcheck.add_overlap(line)
    try:
        return _execute(runner, body, teardown, out)
    finally:
        if not opts.dry_run:
            hostcheck.remove_overlap(line)


def timing_session(
    window: str, system: str, opts: Options, out: Callable[[str], None] = print
) -> int:
    """One session of an exclusive window: stack up, 1 warm-up pass, timed passes, stack down."""
    spec = SYSTEMS[system]
    main = main_checkout()
    worktree = _worktree(opts, spec, main)
    align_on, align_off = plan.alignment_steps(spec, _alignment(opts, spec))
    leg_id = _leg_name(f'T-{system}', align_on)
    paths = plan.LegPaths(
        (opts.raw_root or main / 'benchmark' / 'results' / 'v080' / 'paper')
        / leg_id
        / opts.window_id,
        (opts.docs_root or REPO / 'docs' / 'benchmark-results' / 'v080' / 'paper') / leg_id,
    )
    groups = plan.groups_of(TIMING_SET, opts.only)
    ids = plan.all_recordings(groups)
    passes = schedule.session_passes(
        window, system, ids, schedule_seed=opts.schedule_seed, timed=opts.timed_passes
    )
    runner = Runner(opts.dry_run, out, _sampler_factory(opts, spec))
    shared: dict[str, Any] = {}
    commit = _code_commit(worktree, opts.dry_run)
    body: list[Step] = [
        *_prepare_steps(spec, worktree, main, opts),
        _preflight_step(opts, hostcheck.TIMING, shared),
        *plan.stack_up_steps(spec, worktree, opts.gpu),
        *_identity_steps(spec, shared),
        *align_on,
    ]
    for p in passes:
        state = _Pass(start_utc=_now())
        # One benchmark call per pass in the seeded order: the groups are merged into one corpus.
        merged = plan.Group(TIMING_SET, 'mixed', tuple(e for g in groups for e in g.entries))
        gdir = paths.raw / f'pass{p.index}'
        corpus, bench, hyp = gdir / 'corpus.json', gdir / 'bench', gdir / 'hyp'
        total = sum(e['duration_s'] for e in merged.entries)
        state.groups.append(merged)
        state.bench_dirs.append(bench)
        state.hyp_dirs.append(hyp)
        body += [
            _corpus_step(corpus, merged, p.order),
            plan.bench_step(
                spec,
                corpus,
                plan.dataset_spec('ami', main).audio_root,
                bench,
                label=f'{leg_id}-{window}-{p.kind}{p.index}',
                total_audio_s=total,
                gpu=opts.gpu,
            ),
            plan.export_step(spec, corpus, bench, hyp, commit),
            _provenance_step(spec, hyp),
            _timing_step(state, bench),
            plan.cleanup_step(spec, bench / 'metrics.json'),
            _assemble_step(
                spec,
                leg_id,
                p.kind,
                p.index,
                p.seed,
                p.order,
                paths,
                opts,
                runner,
                state,
                shared,
                worktree,
            ),
        ]
    return _execute(
        runner,
        body,
        [*align_off, *plan.stack_down_steps(spec, worktree), _leftover_step(opts)],
        out,
    )


def _execute(
    runner: Runner, body: list[Step], teardown: list[Step], out: Callable[[str], None]
) -> int:
    """Run ``body``, then always ``teardown`` (a stack is never left up); the first failure is reported."""
    failure: StepError | None = None
    try:
        runner.run(body)
    except StepError as exc:
        failure = exc
    finally:
        try:
            runner.run(teardown)
        except StepError as exc:
            out(f'teardown failed: {exc}')
    if failure:
        out(f'FAILED: {failure}')
        return 1
    return 0
