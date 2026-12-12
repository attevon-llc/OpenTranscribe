"""One system under test for every (model, precision, diarization mode) of the ladder.

The systems are generated from ``ladder_models`` and run on the same stack as ``C`` (the
``paper-v080`` worktree). A model is chosen per job the way ``C`` and ``C-pk`` choose a family:
``benchmark_parallel.py --asr-family F --asr-runtime R --asr-model <catalog id>``, which sets the
user's ``asr_family`` and sends the model as the upload's ``whisper_model``; the engine refuses a
file it served with any other runtime (exit 3). A precision is the admin library's own choice
(``POST /api/admin/local-models/precision``), applied by ``ladder_run`` before the pass.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from paper_bench.ladder_models import LadderError, LadderModel
from paper_bench.systems import SystemSpec

DIAR_MODES = ('cuda', 'cuda-fast')
DEFAULT_DIAR_MODE = DIAR_MODES[0]
#: One fresh stack serves every leg in turn (the ladder never runs two stacks at once).
FRESH_NAME = 'ladder'
PORT_OFFSET = 730
WORKTREE = 'paper-v080'
#: ``models.speakrs-community1.mode`` is a model table, which the engine's environment layer
#: rejects (``ot-engine-config`` ``env.rs``), so only an operator file sets it, and no stack
#: overlay mounts one per run.
FAST_MODE_BLOCKED = (
    'diarization mode cuda-fast is set only in the engine operator file '
    '([models.speakrs-community1] mode = "cuda-fast"); no stack overlay passes one per run yet'
)


@dataclass(frozen=True, slots=True)
class LadderLeg:
    """One leg of the ladder: a model at a precision with a diarization mode."""

    id: str
    model: LadderModel
    precision: str
    diar_mode: str
    spec: SystemSpec
    #: Why the leg cannot run yet, else ``None``.
    blocked: str | None = None

    @property
    def sets_precision(self) -> bool:
        """Whether the leg chooses a weight precision (the Whisper native sets offer a choice)."""
        return len(self.model.precisions) > 1


def leg_id(model: LadderModel, precision: str, diar_mode: str) -> str:
    """``L-<model>-<precision>-<mode>``: hyphens only, so the score file name parses back."""
    return f'L-{model.slug}-{precision}-{diar_mode}'


def _spec(model: LadderModel, precision: str, diar_mode: str) -> SystemSpec:
    sid = leg_id(model, precision, diar_mode)
    return SystemSpec(
        sid,
        f'v0.8.0 Rust engine, {model.catalog_id}, {precision}, diarization {diar_mode}',
        WORKTREE,
        FRESH_NAME,
        PORT_OFFSET,
        bench_flags=(
            '--asr-family',
            model.family,
            '--asr-runtime',
            model.runtime,
            '--asr-model',
            model.catalog_id,
        ),
        cpu_services=('backend', 'ot-engine'),
        run_facts={
            'models': [
                {
                    'catalog_id': model.catalog_id,
                    'engine_id': model.engine_id,
                    'family': model.family,
                    'runtime': model.runtime,
                }
            ],
            'precision': {'asr': precision, 'diar_mode': diar_mode},
        },
    )


def build_legs(
    models: Sequence[LadderModel], diar_modes: Sequence[str] = DIAR_MODES
) -> list[LadderLeg]:
    """Every (model, precision, mode) leg, in manifest order, precisions then modes inside."""
    return [
        LadderLeg(
            leg_id(model, precision, mode),
            model,
            precision,
            mode,
            _spec(model, precision, mode),
            None if mode == DEFAULT_DIAR_MODE else FAST_MODE_BLOCKED,
        )
        for model in models
        for precision in model.precisions
        for mode in diar_modes
    ]


def _known(kind: str, wanted: Collection[str], known: Collection[str]) -> None:
    unknown = sorted(set(wanted) - set(known))
    if unknown:
        raise LadderError(f'unknown {kind} {unknown}; the ladder has {sorted(known)}')


def select(
    legs: Sequence[LadderLeg],
    *,
    models: Collection[str] | None = None,
    precisions: Collection[str] | None = None,
    diar_modes: Collection[str] | None = None,
) -> list[LadderLeg]:
    """The legs of the named catalog models, precisions and modes (``None`` keeps everything)."""
    if models is not None:
        _known('model', models, {leg.model.catalog_id for leg in legs})
    if precisions is not None:
        _known('precision', precisions, {leg.precision for leg in legs})
    if diar_modes is not None:
        _known('diarization mode', diar_modes, {leg.diar_mode for leg in legs})
    return [
        leg
        for leg in legs
        if (models is None or leg.model.catalog_id in models)
        and (precisions is None or leg.precision in precisions)
        and (diar_modes is None or leg.diar_mode in diar_modes)
    ]
