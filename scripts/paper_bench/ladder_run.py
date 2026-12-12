"""Run the ladder: one accuracy leg per system, skipping what is already scored.

Each leg is the paper's accuracy leg on a generated system (``run.run_accuracy``): a fresh stack,
the AMI and ICSI sets with diarization, the three score files, one run file with speed and peak VRAM.
A Whisper leg first chooses its precision through the model library and restarts the engine so the
choice is in force for the slot model too (``engine.proto`` ``SetModelPrecision``: a model is served
at it from its next load, the slot's from the engine's next start), then proves it with a read.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from paper_bench import plan, run
from paper_bench.ladder_systems import LadderLeg
from paper_bench.steps import Step
from paper_bench.systems import ACCURACY_SETS, AccuracyLeg

SCORE_KINDS = ('asr', 'diar_rttm', 'diar_words')
ENGINE_SERVICE = 'ot-engine'
ENGINE_RESTART_TIMEOUT_S = 300
CALL_TIMEOUT_S = 180


def datasets_of(sets: Sequence[str]) -> dict[str, list[str]]:
    """``{set name: its datasets}`` from the corpus manifests."""
    return {name: [g.dataset for g in plan.groups_of(name)] for name in sets}


def audio_seconds(sets: Sequence[str]) -> float:
    """Seconds of audio one leg decodes: every recording of ``sets``."""
    return sum(e['duration_s'] for name in sets for g in plan.groups_of(name) for e in g.entries)


def is_done(leg: LadderLeg, docs_root: Path, sets: Mapping[str, Sequence[str]]) -> bool:
    """Whether every score file and a run file of the leg exist (the leg is then skipped)."""
    leg_dir = docs_root / leg.id
    scores = [
        leg_dir / f'scores_{leg.id}_{name}_{dataset}_{kind}.json'
        for name, datasets in sets.items()
        for dataset in datasets
        for kind in SCORE_KINDS
    ]
    return all(p.is_file() for p in scores) and any(leg_dir.rglob('run-*.json'))


def pending(
    legs: Sequence[LadderLeg],
    docs_root: Path,
    sets: Mapping[str, Sequence[str]],
    *,
    force: bool = False,
) -> list[LadderLeg]:
    """The legs still to run (all of them with ``force``)."""
    return [leg for leg in legs if force or not is_done(leg, docs_root, sets)]


def _paper(*args: str) -> tuple[str, ...]:
    return (sys.executable, str(plan.SCRIPTS / 'paper_benchmark.py'), *args)


def setup_steps(leg: LadderLeg, worktree: Path) -> list[Step]:
    """Steps after the stack is up that put the leg's precision in force and prove it.

    The engine restarts through ``opentr.sh`` (compose ``restart -t <CUDA stop grace>``, issue
    #782) from the stack's own worktree, so the slot model is loaded at the new precision.
    """
    if not leg.sets_precision:
        return []
    spec, model, precision = leg.spec, leg.model.catalog_id, leg.precision
    env = plan.stack_env(spec)
    flags = ('--model', model, '--precision', precision)
    return [
        Step(
            f'set-precision-{precision}',
            _paper('set-precision', *flags),
            env=env,
            timeout_s=CALL_TIMEOUT_S,
        ),
        Step(
            'engine-restart',
            (
                './opentr.sh',
                'restart-backend',
                '--fresh',
                spec.fresh_name,
                '--only',
                ENGINE_SERVICE,
            ),
            cwd=worktree,
            timeout_s=ENGINE_RESTART_TIMEOUT_S,
        ),
        Step(
            'engine-healthy',
            (
                sys.executable,
                str(plan.SCRIPTS / 'lib' / 'stack_target.py'),
                'check',
                '--project',
                spec.project,
                '--no-banner',
                '--require',
                'healthy',
            ),
            timeout_s=plan.BOOT_TIMEOUT_S,
        ),
        Step(
            f'check-precision-{precision}',
            _paper('check-precision', *flags),
            env=env,
            timeout_s=CALL_TIMEOUT_S,
        ),
    ]


def run_leg(leg: LadderLeg, opts: run.Options, out: Callable[[str], None] = print) -> int:
    """Run one leg (or print its steps with ``opts.dry_run``); a blocked leg exits 2."""
    if leg.blocked:
        out(f'{leg.id}: blocked: {leg.blocked}')
        return 2
    accuracy = AccuracyLeg(leg.id, opts.sets or ACCURACY_SETS)
    return run.run_accuracy(
        leg.id,
        accuracy,
        leg.spec,
        replace(opts, sets=accuracy.sets),
        out,
        lambda worktree: setup_steps(leg, worktree),
    )
