"""The systems under test, the legs, and where each set's audio and references live.

Everything a leg needs to start a stack, point the benchmark client at it and prove it is the system it
claims to be is data here, so ``paper_benchmark.py run --dry-run`` prints exactly what a real run
would execute. Pins follow plan section 2: each v0.7.0 system runs from its own worktree
(``paper-v070*``, detached at ``b4df535d1``, owner decision O-1, each with its own ``.env``), C from the
``paper-v080`` worktree at the freeze tag.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
CORPUS_DIR = REPO / 'docs' / 'results' / 'benchmark-corpus'
NAS_ROOT = Path('/mnt/nas/datasets/speech')
GPU_INDEX = 1
#: The v0.7.0 commit A, B and B-fp16 run from (owner decision O-1; ML path equals the published image).
V070_COMMIT = 'b4df535d1'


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
    #: Lines the system's worktree ``.env`` must hold (``None`` removes the line). v0.7.0's
    #: containers read these through ``env_file`` only, so they cannot be set from the command line.
    env_file: dict[str, str | None] = field(default_factory=dict)
    #: ``benchmark_parallel.py`` flags choosing the ASR family and runtime the run asks for.
    bench_flags: tuple[str, ...] = ()
    #: Container environment that must hold after the stack is up, else the run is refused
    #: (an unset variable reads as the empty string).
    expect_env: dict[str, str] = field(default_factory=dict)
    #: ``media_file.diarization_provider`` every exported transcript must carry.
    diarization_provider: str | None = None
    #: Compose services whose cgroup CPU and peak memory are recorded per file.
    cpu_services: tuple[str, ...] = ('backend', 'celery-worker')
    #: ``models`` and ``precision`` entries written into the ``system`` block of every run file, so
    #: a result says which model and precision produced it (the model ladder sets them).
    run_facts: dict[str, Any] = field(default_factory=dict)

    @property
    def project(self) -> str:
        """The compose project of the system's fresh stack."""
        return f'otfresh-{self.fresh_name}'

    @property
    def is_v070(self) -> bool:
        """Whether the system runs the v0.7.0 stack (pinned commit) rather than the engine."""
        return self.worktree.startswith('paper-v070')


V070_SERVICES = ('backend', 'celery-worker', 'diar-native')
#: Variables the three v0.7.0 systems differ in; every one is written, so a stray line copied from
#: the owner's ``.env`` cannot change what a system is.
_V070_SIDECAR = {'ENGINE_DIARIZER_BACKEND': 'native', 'ENGINE_DIARIZER_REQUIRE_SIDECAR': 'true'}
SYSTEMS: dict[str, SystemSpec] = {
    'A': SystemSpec(
        'A',
        'v0.7.0, PyTorch pyannote',
        'paper-v070-a',
        'ppa',
        710,
        start_flags=('--no-diar-native',),
        env_file={
            'ENGINE_DIARIZER_BACKEND': 'pyannote',
            'ENGINE_DIARIZER_REQUIRE_SIDECAR': None,
            'WHISPER_COMPUTE_TYPE': None,
        },
        expect_env={'ENGINE_DIARIZER_BACKEND': 'pyannote', 'WHISPER_COMPUTE_TYPE': ''},
        diarization_provider='pyannote',
        cpu_services=('backend', 'celery-worker'),
    ),
    'B': SystemSpec(
        'B',
        'v0.7.0, diar-native sidecar',
        'paper-v070',
        'ppb',
        711,
        env_file={**_V070_SIDECAR, 'WHISPER_COMPUTE_TYPE': None},
        expect_env={**_V070_SIDECAR, 'WHISPER_COMPUTE_TYPE': ''},
        diarization_provider='native',
        cpu_services=V070_SERVICES,
    ),
    'B-fp16': SystemSpec(
        'B-fp16',
        'v0.7.0, diar-native sidecar, Whisper float16',
        'paper-v070-fp16',
        'ppf',
        712,
        env_file={**_V070_SIDECAR, 'WHISPER_COMPUTE_TYPE': 'float16'},
        expect_env={**_V070_SIDECAR, 'WHISPER_COMPUTE_TYPE': 'float16'},
        diarization_provider='native',
        cpu_services=V070_SERVICES,
    ),
    'C': SystemSpec(
        'C',
        'v0.8.0 Rust engine',
        'paper-v080',
        'ppc',
        720,
        bench_flags=('--asr-family', 'whisper', '--asr-runtime', 'native'),
        cpu_services=('backend', 'ot-engine'),
    ),
    'C-pk': SystemSpec(
        'C-pk',
        'v0.8.0 Rust engine, Parakeet TDT 0.6B v3',
        'paper-v080',
        'ppk',
        721,
        bench_flags=('--asr-family', 'parakeet', '--asr-runtime', 'scriptrs'),
        cpu_services=('backend', 'ot-engine'),
    ),
}


@dataclass(frozen=True, slots=True)
class SetSpec:
    """Where a dataset's audio, references and RTTMs live, keyed by the manifest's ``dataset``."""

    refs_subdir: str
    audio_root: Path
    rttm_root: Path


def dataset_spec(dataset: str) -> SetSpec:
    """Audio and reference locations of a dataset; raises for an unknown one."""
    if dataset in ('ami', 'icsi'):
        return SetSpec(dataset, NAS_ROOT, NAS_ROOT)
    raise ValueError(f'no audio and reference location known for dataset {dataset!r}')


@dataclass(frozen=True, slots=True)
class AccuracyLeg:
    """An accuracy leg: the system it runs and the sets it scores."""

    system: str
    sets: tuple[str, ...]


ACCURACY_SETS = ('paper_tonight_ami8', 'paper_tonight_icsi4')
ACCURACY_LEGS: dict[str, AccuracyLeg] = {
    'A-C': AccuracyLeg('C', ACCURACY_SETS),
    'A-B': AccuracyLeg('B', ACCURACY_SETS),
    'A-A': AccuracyLeg('A', ACCURACY_SETS),
    'A-Bfp16': AccuracyLeg('B-fp16', ('paper_tonight_ami8',)),
    'A-pk': AccuracyLeg('C-pk', ACCURACY_SETS),
}
TIMING_SET = 'paper_timing_t3'
TIMING_LEGS = {f'T-{sid}': sid for sid in SYSTEMS}
#: Legs whose results the pre-registered statistics read. Every other leg (forced alignment on, other
#: timing sets, concurrency, memory caps, ...) is descriptive and lives under its own leg directory.
STATS_LEGS = frozenset([*ACCURACY_LEGS, *TIMING_LEGS])
