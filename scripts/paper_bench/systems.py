"""The systems under test, the legs, and where each set's audio and references live.

Everything a leg needs to start a stack, point the benchmark client at it and prove it is the system it
claims to be is data here, so ``paper_benchmark.py run --dry-run`` prints exactly what a real run
would execute. Pins follow plan section 2: v0.7.0 systems run from the ``paper-v070`` worktree
(detached at ``b4df535d1``, owner decision O-1), C from the ``paper-v080`` worktree at the freeze tag.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CORPUS_DIR = REPO / 'docs' / 'benchmark-corpus'
NAS_ROOT = Path('/mnt/nas/datasets/speech')
GPU_INDEX = 1
#: The v0.7.0 commit A, B and B-fp16 run from (owner decision O-1; ML path equals the published image).
V070_COMMIT = 'b4df535d1'
FORBIDDEN_GPUS = (0,)


def main_checkout() -> Path:
    """The main checkout (parent of git's common dir): holds the git-ignored ``benchmark/`` tree."""
    common = subprocess.run(
        ['git', '-C', str(REPO), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    ).stdout.strip()
    return Path(common).parent


@dataclass(frozen=True, slots=True)
class SystemSpec:
    """One system under test and everything needed to bring it up and recognise it."""

    id: str
    label: str
    worktree: str
    fresh_name: str
    port_offset: int
    start_flags: tuple[str, ...] = ()
    start_env: dict[str, str] = field(default_factory=dict)
    #: ``benchmark_parallel.py`` flags choosing the ASR family and runtime the run asks for.
    bench_flags: tuple[str, ...] = ()
    #: Container environment that must hold after the stack is up, else the run is refused.
    expect_env: dict[str, str] = field(default_factory=dict)
    #: ``media_file.diarization_provider`` every exported transcript must carry.
    diarization_provider: str | None = None
    #: Compose services whose cgroup CPU is recorded per file.
    cpu_services: tuple[str, ...] = ('backend', 'celery-worker')

    @property
    def project(self) -> str:
        """The compose project of the system's fresh stack."""
        return f'otfresh-{self.fresh_name}'


V070_SERVICES = ('backend', 'celery-worker', 'diar-native')
SYSTEMS: dict[str, SystemSpec] = {
    'A': SystemSpec(
        'A',
        'v0.7.0, PyTorch pyannote',
        'paper-v070',
        'ppa',
        710,
        start_flags=('--no-diar-native',),
        start_env={'ENGINE_DIARIZER_BACKEND': 'pyannote'},
        expect_env={'ENGINE_DIARIZER_BACKEND': 'pyannote'},
        diarization_provider='pyannote',
        cpu_services=('backend', 'celery-worker'),
    ),
    'B': SystemSpec(
        'B',
        'v0.7.0, diar-native sidecar',
        'paper-v070',
        'ppb',
        711,
        expect_env={'ENGINE_DIARIZER_BACKEND': 'native'},
        diarization_provider='native',
        cpu_services=V070_SERVICES,
    ),
    'B-fp16': SystemSpec(
        'B-fp16',
        'v0.7.0, diar-native sidecar, Whisper float16',
        'paper-v070',
        'ppf',
        712,
        start_env={'WHISPER_COMPUTE_TYPE': 'float16'},
        expect_env={'ENGINE_DIARIZER_BACKEND': 'native', 'WHISPER_COMPUTE_TYPE': 'float16'},
        diarization_provider='native',
        cpu_services=V070_SERVICES,
    ),
    'C': SystemSpec(
        'C',
        'v0.8.0 Rust engine',
        'paper-v080',
        'ppc',
        720,
        bench_flags=(
            '--asr-family',
            'whisper',
            '--asr-runtime',
            'native',
        ),
        cpu_services=('backend', 'engine'),
    ),
}


@dataclass(frozen=True, slots=True)
class SetSpec:
    """Where a dataset's audio, references and RTTMs live, keyed by the manifest's ``dataset``."""

    refs_subdir: str
    audio_root: Path
    rttm_root: Path


def dataset_spec(dataset: str, main: Path) -> SetSpec:
    """Audio and reference locations of a dataset; raises for an unknown one."""
    if dataset in ('ami', 'icsi'):
        return SetSpec(dataset, NAS_ROOT, NAS_ROOT)
    if dataset == 'karpathy':
        root = main / 'benchmark' / 'diarization-boundary' / 'karpathy' / 'karpathy_kwSVtQ7dziU'
        return SetSpec('karpathy', root, root)
    raise ValueError(f'no audio and reference location known for dataset {dataset!r}')


@dataclass(frozen=True, slots=True)
class AccuracyLeg:
    """An accuracy leg: the system it runs and the sets it scores."""

    system: str
    sets: tuple[str, ...]


ACCURACY_SETS = ('paper_tonight_ami8', 'paper_tonight_icsi4', 'parity_karpathy')
ACCURACY_LEGS: dict[str, AccuracyLeg] = {
    'A-C': AccuracyLeg('C', ACCURACY_SETS),
    'A-B': AccuracyLeg('B', ACCURACY_SETS),
    'A-A': AccuracyLeg('A', ACCURACY_SETS),
    'A-Bfp16': AccuracyLeg('B-fp16', ('paper_tonight_ami8', 'parity_karpathy')),
}
TIMING_SET = 'paper_timing_t3'
TIMING_LEGS = {f'T-{sid}': sid for sid in SYSTEMS}
