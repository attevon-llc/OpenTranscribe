"""The full-programme legs that are not passes over a corpus: cold start, components, determinism.

* ``K-C`` / ``K-B``  cold start (plan 5.5): rounds of ``paper_benchmark.py cold-start`` (stop or restart,
  drop the model files from the page cache, start, time until healthy), each followed by one ES2004a
  upload whose wall is the time to the first transcript. C alternates a warm and an emptied CUDA kernel
  cache; B restarts only the GPU worker (the sidecar stays warm).
* ``U``              component benchmarks without the app: ``scripts/bench/wn_oracle/run-pipeline-leg.sh
  --with-sweep`` (ot-whisper against faster-whisper on identical windows) and ``spike-speakrs-diarize``
  on the timing set T3 (the speakrs diarizer alone; baseline-3's manifest is an index, not an upload manifest). The sidecar side of that comparison is the diarization
  time inside the T-B runs; no tool times the sidecar alone.
* ``B-1``            ``ot-whisper-bench determinism --device cuda`` (groups 1 and 8, beams 1 and 5).

Every leg is a ``ToolPlan`` wrapped by ``tool_session.run_tool_session``.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from paper_bench import coldstart, plan, run, schedule
from paper_bench.steps import Context, Step, StepError
from paper_bench.systems import CORPUS_DIR, REPO, main_checkout
from paper_bench.tool_session import ToolPlan, Where, run_tool_session

COLD_RECORDING = 'ES2004a'
COLD_SET = 'paper_timing_t3'  # also the set the speakrs spike runs on (leg U)
COLD_ROUNDS = 5
#: Environment variables ``run-pipeline-leg.sh`` reads for the exported models and the oracle.
COMPONENT_ENV = ('WN_MODELS_DIR', 'WN_FW_MODELS_DIR', 'WN_ORACLE_DIR')
DETERMINISM_GROUPS = '1,8'
DETERMINISM_BEAMS = '1,5'


def _cold_models_dir(where: Where) -> Path:
    """What a cold start evicts: the engine's models directory, or the main checkout's model cache."""
    if where.spec.is_v070:
        return Path(main_checkout()) / 'models'
    return Path(where.worktree) / '.fresh' / str(where.spec.fresh_name) / 'engine' / 'models'


def _first_transcript_steps(where: Where, number: int) -> tuple[list[Step], Path]:
    """One ES2004a upload (``--sequential``): its wall is the time to the first transcript."""
    (group,) = plan.groups_of(COLD_SET, [COLD_RECORDING])
    gdir = where.raw / f'first-{number}'
    corpus, bench = gdir / 'corpus.json', gdir / 'bench'
    audio, link = plan.audio_root([group], gdir / 'audio')
    total = sum(e['duration_s'] for e in group.entries)
    steps = [
        Step(
            f'first-corpus-{number}',
            call=lambda _: plan.write_corpus(corpus, plan.corpus_for(group)),
        ),
        *([link] if link else []),
        plan.bench_step(
            where.spec,
            corpus,
            audio,
            bench,
            label=f'{where.spec.id}-cold-{number}',
            total_audio_s=total,
            gpu=where.opts.gpu,
        ),
        plan.cleanup_step(where.spec, bench / 'metrics.json'),
    ]
    return steps, bench / 'metrics.json'


def cold_start_plan(where: Where) -> ToolPlan:
    """K-C and K-B: ``COLD_ROUNDS`` rounds per state, each with its first-transcript upload."""
    spec = where.spec
    cli = (sys.executable, str(plan.BENCH / 'paper_benchmark.py'), 'cold-start')
    models = _cold_models_dir(where)
    states = [False] if spec.is_v070 else [False, True]
    result = ToolPlan()
    if not spec.is_v070:
        result.steps.append(plan.engine_container_step(spec))
    rounds: list[tuple[Path, Path]] = []
    for _ in range(COLD_ROUNDS):
        for wipe in states:
            index = len(rounds) + 1
            doc = where.raw / f'round-{index}.json'
            if spec.is_v070:
                kind = (
                    'worker',
                    '--container',
                    '{worker_container}',
                    '--fresh',
                    spec.fresh_name,
                    '--cwd',
                    str(where.worktree),
                )
            else:
                kind = (
                    'engine',
                    '--container',
                    '{engine_container}',
                    *(('--wipe-kernel-cache',) if wipe else ()),
                )
            result.steps.append(
                Step(
                    f'cold-round-{index}',
                    (*cli, *kind, '--models-dir', str(models), '--out', str(doc)),
                    env=plan.stack_env(spec),
                    timeout_s=coldstart.READY_TIMEOUT_S + 600,
                )
            )
            first_steps, metrics = _first_transcript_steps(where, index)
            result.steps += first_steps
            rounds.append((doc, metrics))
    summary = where.raw / 'cold-start.json'
    result.steps.append(Step('cold-summary', call=lambda _: _write_summary(rounds, summary)))
    result.outputs.append(('cold-start', summary, True))
    return result


def _write_summary(rounds: list[tuple[Path, Path]], out: Path) -> None:
    """Join each round's ready seconds with its first-transcript wall into one aggregate file."""
    docs: list[dict[str, Any]] = []
    for doc_path, metrics in rounds:
        doc = json.loads(doc_path.read_text(encoding='utf-8'))
        doc['first_transcript_s'] = coldstart.read_first_transcript_s(metrics)
        docs.append(doc)
    out.write_text(json.dumps(coldstart.summarize(docs), indent=2) + '\n', encoding='utf-8')


def _need_env(names: tuple[str, ...]) -> Step:
    def check(_: Context) -> None:
        missing = [n for n in names if not os.environ.get(n)]
        if missing:
            raise StepError(
                f'set {", ".join(missing)} (exported Whisper models, oracle): see run-pipeline-leg.sh'
            )

    return Step('component-environment', call=check)


def component_plan(where: Where) -> ToolPlan:
    """U: the Whisper pipeline sweep and the speakrs diarizer on baseline-3, on the card, no stack."""
    opts = where.opts
    gpu = str(opts.gpu)
    out = REPO / 'docs' / 'results' / 'benchmarks' / 'v080' / 'paper' / 'U' / opts.window_id
    spike_dir = (
        opts.spike_bin_dir or where.worktree / 'tools' / 'engine-spikes' / 'target' / 'release'
    )
    groups = plan.groups_of(COLD_SET)
    audio, link = plan.audio_root(groups, where.raw / 'audio')
    spike_out = where.raw / 'spike-diar'
    return ToolPlan(
        stack=False,
        steps=[
            _need_env(COMPONENT_ENV),
            Step(
                'whisper-pipeline-sweep',
                (
                    str(REPO / 'scripts' / 'bench' / 'wn_oracle' / 'run-pipeline-leg.sh'),
                    '--gpu',
                    gpu,
                    '--out',
                    str(out),
                    '--work-dir',
                    str(where.raw / 'wn'),
                    '--with-sweep',
                    '--sets',
                    'ami-test16',
                ),
                env={'CUDA_DEVICE_ORDER': 'PCI_BUS_ID'},
                timeout_s=3600,
                sampled=True,
            ),
            *([link] if link else []),
            Step(
                'speakrs-diarize',
                (
                    str(spike_dir / 'spike-speakrs-diarize'),
                    '--corpus-file',
                    str(CORPUS_DIR / f'{COLD_SET}.json'),
                    '--audio-dir',
                    str(audio),
                    '--out-dir',
                    str(spike_out),
                ),
                env={'CUDA_DEVICE_ORDER': 'PCI_BUS_ID', 'CUDA_VISIBLE_DEVICES': gpu},
                timeout_s=3600,
                sampled=True,
            ),
        ],
        outputs=[('sweep', out / 'sweep.json', False), ('speakrs-run-records', spike_out, False)],
    )


def determinism_plan(where: Where) -> ToolPlan:
    """B-1: the CUDA decode lane's run-to-run and group-count invariance, one recording."""
    opts = where.opts
    report = where.raw / 'determinism.json'
    return ToolPlan(
        stack=False,
        binaries=('ot-whisper-bench',),
        steps=[
            Step(
                'need-determinism-inputs',
                call=lambda _: _need_inputs(opts),
            ),
            Step(
                'whisper-determinism',
                (
                    str(where.bin_dir / 'ot-whisper-bench'),
                    'determinism',
                    '--device',
                    'cuda',
                    '--model',
                    str(opts.det_model),
                    '--windows',
                    str(opts.det_windows),
                    '--recording',
                    str(opts.det_recording),
                    '--groups',
                    DETERMINISM_GROUPS,
                    '--beam',
                    DETERMINISM_BEAMS,
                    '--report',
                    str(report),
                ),
                env={'CUDA_DEVICE_ORDER': 'PCI_BUS_ID', 'CUDA_VISIBLE_DEVICES': str(opts.gpu)},
                timeout_s=3600,
                sampled=True,
            ),
        ],
        outputs=[('determinism', report, True)],
    )


def _need_inputs(opts: run.Options) -> None:
    missing = [
        flag
        for flag, value in (
            ('--det-model', opts.det_model),
            ('--det-windows', opts.det_windows),
            ('--det-recording', opts.det_recording),
        )
        if not value
    ]
    if missing:
        raise StepError(f'leg B-1 needs {", ".join(missing)}')


BUILDERS: dict[str, Callable[[Where], ToolPlan]] = {
    'K-C': cold_start_plan,
    'K-B': cold_start_plan,
    'U': component_plan,
    'B-1': determinism_plan,
}


def programme_session(
    window: str,
    session: schedule.Session,
    opts: run.Options,
    out: Callable[[str], None] = print,
) -> int:
    """One cold-start, component or determinism leg."""
    return int(run_tool_session(window, session, opts, out, BUILDERS))
