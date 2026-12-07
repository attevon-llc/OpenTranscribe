"""Build the steps of a leg: stack, passes, scoring (pure functions; nothing runs here).

Composition of the repo's existing tools only (plan section 11.2): ``./opentr.sh`` for the stack,
``benchmark_parallel.py --upload --sequential`` for the pass, ``export_hypotheses.py`` for the
transcripts, ``build_word_refs.py`` to verify the references against their pinned hashes, and the two
parity scorers. The new code is the orchestration and the facts it records.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from paper_bench.steps import Step
from paper_bench.systems import CORPUS_DIR, GPU_INDEX, REPO, SystemSpec, dataset_spec

SCRIPTS = REPO / 'scripts'
BOOT_TIMEOUT_S = 1800
STOP_TIMEOUT_S = 600
SCORE_TIMEOUT_S = 1800
COOLDOWN_S = 5
#: tcpWER collar of the CHiME-7 DASR protocol (plan section 4.1).
TCPWER_COLLAR_S = 5


@dataclass(frozen=True, slots=True)
class LegPaths:
    """Where one leg's files go: raw outputs (git-ignored, main checkout) and committed results."""

    raw: Path
    docs: Path

    def group(self, set_name: str, dataset: str) -> Path:
        """Directory of one dataset group of a set."""
        return self.raw / f'{set_name}-{dataset}'

    def score(self, system: str, set_name: str, dataset: str, kind: str) -> Path:
        """Path of one committed score file."""
        return self.docs / f'scores_{system}_{set_name}_{dataset}_{kind}.json'


@dataclass(frozen=True, slots=True)
class Group:
    """The recordings of one set that share a dataset (so one audio root and one reference dir)."""

    set_name: str
    dataset: str
    entries: tuple[dict[str, Any], ...]


def load_manifest(name: str) -> dict[str, Any]:
    """Read a manifest of ``docs/benchmark-corpus`` by name."""
    path = CORPUS_DIR / (name if name.endswith('.json') else f'{name}.json')
    manifest: dict[str, Any] = json.loads(path.read_text(encoding='utf-8'))
    return manifest


def groups_of(set_name: str, only: Sequence[str] = ()) -> list[Group]:
    """Split a set by dataset, keeping only ``only`` recording ids when given (unknown ids fail)."""
    manifest = load_manifest(set_name)
    entries = manifest['files']
    if only:
        known = {e['recording_id'] for e in entries}
        unknown = [r for r in only if r not in known]
        if unknown:
            raise ValueError(f'{set_name} does not contain {unknown}')
        entries = [e for e in entries if e['recording_id'] in only]
    by_dataset: dict[str, list[dict[str, Any]]] = {}
    for entry in sorted(entries, key=lambda e: e['recording_id']):
        by_dataset.setdefault(entry['dataset'], []).append(entry)
    return [Group(set_name, ds, tuple(es)) for ds, es in by_dataset.items()]


def corpus_for(group: Group, order: Sequence[str] | None = None) -> dict[str, Any]:
    """A ``corpus.json``-shaped manifest of the group's files, in ``order`` when given."""
    manifest = load_manifest(group.set_name)
    entries = {e['recording_id']: e for e in group.entries}
    ids = list(order) if order else sorted(entries)
    return {
        **{k: v for k, v in manifest.items() if k not in ('files', 'total_audio_h')},
        'total_audio_h': round(sum(entries[i]['duration_s'] for i in ids) / 3600, 3),
        'files': [entries[i] for i in ids],
    }


def write_corpus(path: Path, corpus: dict[str, Any]) -> None:
    """Write a corpus manifest where ``benchmark_parallel.py --corpus-file`` will read it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(corpus, indent=1) + '\n', encoding='utf-8')


def stack_env(spec: SystemSpec) -> dict[str, str]:
    """Environment that makes the repo's bench tools resolve this system's stack by compose label."""
    return {'COMPOSE_PROJECT_NAME': spec.project, 'CUDA_DEVICE_ORDER': 'PCI_BUS_ID'}


def service_containers(spec: SystemSpec, run: Callable[..., Any] = subprocess.run) -> list[str]:
    """Running container ids of ``spec.cpu_services`` in the system's compose project.

    Selected by compose labels (an exact match, unlike ``--filter name=``); a service the system does
    not run (A has no sidecar) simply yields none. Their cgroups give the per-file CPU seconds.
    """
    ids: list[str] = []
    for service in spec.cpu_services:
        done = run(
            [
                'docker',
                'ps',
                '--filter',
                f'label=com.docker.compose.project={spec.project}',
                '--filter',
                f'label=com.docker.compose.service={service}',
                '--format',
                '{{.ID}}',
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        ids += done.stdout.split()
    return ids


def stack_up_steps(
    spec: SystemSpec,
    worktree: Path,
    gpu: int = GPU_INDEX,
    env: dict[str, str] | None = None,
) -> list[Step]:
    """Start the fresh stack from the system's worktree and capture the containers later steps use."""
    target = [sys.executable, str(SCRIPTS / 'lib' / 'stack_target.py')]
    project = ['--project', spec.project, '--no-banner']
    return [
        Step(
            f'stack-up-{spec.id}',
            (
                './opentr.sh',
                'start',
                'dev',
                '--fresh',
                spec.fresh_name,
                '--port-offset',
                str(spec.port_offset),
                '--gpu-device',
                str(gpu),
                *spec.start_flags,
            ),
            env=env or {},
            cwd=worktree,
            timeout_s=BOOT_TIMEOUT_S,
        ),
        Step(
            f'stack-healthy-{spec.id}',
            (*target, 'check', *project, '--require', 'healthy'),
            timeout_s=BOOT_TIMEOUT_S,
        ),
        Step('db-container', (*target, 'container', 'postgres', *project), capture='db_container'),
        Step(
            'worker-container',
            (*target, 'container', 'celery-worker', *project),
            capture='worker_container',
        ),
    ]


def stack_down_steps(spec: SystemSpec, worktree: Path) -> list[Step]:
    """Stop the fresh stack (volumes are kept)."""
    return [
        Step(
            f'stack-down-{spec.id}',
            ('./opentr.sh', 'stop', '--fresh', spec.fresh_name),
            cwd=worktree,
            timeout_s=STOP_TIMEOUT_S,
        )
    ]


def alignment_steps(spec: SystemSpec, languages: Sequence[str]) -> tuple[list[Step], list[Step]]:
    """``(on, off)`` steps that turn CTC forced alignment on for ``languages`` and back to the default.

    ``engine.forced_alignment_languages`` lives in the stack's database and a stopped stack keeps its
    volumes, so ``off`` runs in the teardown (exit 4, stack unreachable, is not a second failure).
    """
    if not languages:
        return [], []
    cmd = (sys.executable, str(SCRIPTS / 'paper_benchmark.py'), 'forced-alignment')
    return (
        [
            Step(
                'forced-alignment-on',
                (*cmd, '--languages', ','.join(languages)),
                env=stack_env(spec),
                timeout_s=120,
            )
        ],
        [
            Step(
                'forced-alignment-off',
                (*cmd, '--reset'),
                env=stack_env(spec),
                timeout_s=120,
                ok_codes=(0, 4),
            )
        ],
    )


def env_probe_step(
    spec: SystemSpec, container: str = '{worker_container}', key: str = 'env_probe'
) -> Step:
    """Read the expected variables from a running container (proof the system is what it claims)."""
    names = ' '.join(sorted(spec.expect_env)) or 'HOME'
    script = f'for k in {names}; do printf "%s=%s\\n" "$k" "$(printenv "$k")"; done'
    return Step(
        f'env-probe-{spec.id}-{key}',
        ('docker', 'exec', container, 'sh', '-c', script),
        timeout_s=60,
        capture=key,
    )


def engine_container_step(spec: SystemSpec) -> Step:
    """Capture the engine container (``{engine_container}``) of the system's stack."""
    return Step(
        'engine-container',
        (
            sys.executable,
            str(SCRIPTS / 'lib' / 'stack_target.py'),
            'container',
            'ot-engine',
            '--project',
            spec.project,
            '--no-banner',
        ),
        capture='engine_container',
    )


def parse_env_probe(text: str) -> dict[str, str]:
    """``KEY=value`` lines to a mapping (a variable that is unset reads as the empty string)."""
    return {k: v for k, _, v in (line.partition('=') for line in text.splitlines()) if k}


def check_env(spec: SystemSpec, observed: dict[str, str]) -> list[str]:
    """Mismatches between the container's environment and what the system is meant to run."""
    return [
        f'{k}: expected {want!r}, container has {observed.get(k, "")!r}'
        for k, want in spec.expect_env.items()
        if observed.get(k, '') != want
    ]


def bench_step(
    spec: SystemSpec,
    corpus: Path,
    audio_root: Path,
    out: Path,
    *,
    label: str,
    total_audio_s: float,
    gpu: int = GPU_INDEX,
    concurrency: int = 1,
) -> Step:
    """One upload pass of ``corpus`` (keeps the uploads for the export that follows).

    Concurrency 1 is one file at a time (``--sequential``); ``c`` > 1 is one batch of ``c`` files
    dispatched together, so the corpus of such a step holds exactly ``c`` files.
    """
    mode = (
        ('--sequential', '--batches', '1') if concurrency == 1 else ('--batches', str(concurrency))
    )
    return Step(
        'benchmark',
        (
            sys.executable,
            str(SCRIPTS / 'benchmark_parallel.py'),
            '--corpus-file',
            str(corpus),
            '--upload',
            '--keep-uploads',
            *mode,
            '--audio-dir',
            str(audio_root),
            '--output',
            str(out),
            '--gpu-id',
            str(gpu),
            '--cooldown',
            str(COOLDOWN_S),
            '--run-label',
            label,
            *spec.bench_flags,
        ),
        env=stack_env(spec),
        timeout_s=int(total_audio_s * 0.5) + 1800,
        sampled=True,
    )


def export_step(
    spec: SystemSpec, corpus: Path, bench_out: Path, hyp_out: Path, commit: str
) -> Step:
    """Export the pass's transcripts as ``ot-parity-hyp/v1`` files before the uploads are deleted."""
    return Step(
        'export-hypotheses',
        (
            sys.executable,
            str(SCRIPTS / 'export_hypotheses.py'),
            '--db-container',
            '{db_container}',
            '--run-metrics',
            str(bench_out / 'metrics.json'),
            '--map',
            str(corpus),
            '--system',
            spec.id,
            '--out',
            str(hyp_out),
            '--commit',
            commit,
        ),
        timeout_s=900,
    )


def cleanup_step(spec: SystemSpec, metrics: Path) -> Step:
    """Delete the pass's uploads so the next pass can upload the same files again."""
    return Step(
        'cleanup-uploads',
        (
            sys.executable,
            str(SCRIPTS / 'paper_benchmark.py'),
            'cleanup-uploads',
            '--metrics',
            str(metrics),
        ),
        env=stack_env(spec),
        timeout_s=1800,
    )


def refs_steps(group: Group, refs_dir: Path, main: Path) -> list[Step]:
    """Rebuild the references from the NAS and verify them against their pinned sha256 manifest."""
    builder = (sys.executable, str(SCRIPTS / 'parity' / 'build_word_refs.py'))
    if group.dataset == 'karpathy':
        args = (
            '--corpus',
            'karpathy',
            '--karpathy-dir',
            str(dataset_spec('karpathy', main).audio_root),
        )
    else:
        ids = ','.join(e['recording_id'] for e in group.entries)
        args = ('--corpus', group.dataset, '--meetings', ids)
    return [
        Step(
            f'verify-references-{group.dataset}',
            (*builder, *args, '--out-dir', str(refs_dir)),
            timeout_s=900,
        )
    ]


def score_steps(
    spec: SystemSpec,
    group: Group,
    hyp_dir: Path,
    refs_dir: Path,
    paths: LegPaths,
    main: Path,
    whisper_spelling: Path | None,
) -> list[Step]:
    """ASR (repo normaliser, Whisper's on the pinned spelling map, tcpWER) and DER both ways."""
    rttm_root = dataset_spec(group.dataset, main).rttm_root
    ref = str(refs_dir / dataset_spec(group.dataset, main).refs_subdir)
    common = ('--hyp', str(hyp_dir), '--ref', ref)
    asr_extra = (
        '--normalizer',
        'whisper',
        *(('--whisper-spelling', str(whisper_spelling)) if whisper_spelling else ()),
        '--tcpwer-collar',
        str(TCPWER_COLLAR_S),
    )
    asr = (sys.executable, str(SCRIPTS / 'score_asr_parity.py'))
    diar = (sys.executable, str(SCRIPTS / 'score_diar_parity.py'))
    sid, name, ds = spec.id, group.set_name, group.dataset
    return [
        Step(
            f'score-asr-{ds}',
            (*asr, *common, *asr_extra, '--out', str(paths.score(sid, name, ds, 'asr'))),
            timeout_s=SCORE_TIMEOUT_S,
        ),
        Step(
            f'score-diar-segments-{ds}',
            (
                *diar,
                *common,
                '--rttm-root',
                str(rttm_root),
                '--out',
                str(paths.score(sid, name, ds, 'diar_rttm')),
            ),
            timeout_s=SCORE_TIMEOUT_S,
        ),
        Step(
            f'score-diar-words-{ds}',
            (
                *diar,
                *common,
                '--rttm-root',
                str(rttm_root),
                '--ref-turns',
                'words',
                '--out',
                str(paths.score(sid, name, ds, 'diar_words')),
            ),
            timeout_s=SCORE_TIMEOUT_S,
        ),
    ]


def audio_root(groups: Sequence[Group], main: Path, link_dir: Path) -> tuple[Path, Step | None]:
    """The ``--audio-dir`` for ``groups`` and the step that builds it when their roots differ.

    One dataset has one root and is read in place. A set that spans datasets (T8 holds AMI, ICSI and
    the Karpathy recording) gets ``link_dir``: one symlink per corpus ``filename`` to the real file,
    so no audio is copied.
    """
    roots = {dataset_spec(g.dataset, main).audio_root for g in groups}
    if len(roots) == 1:
        return next(iter(roots)), None
    links = {
        entry['filename']: dataset_spec(g.dataset, main).audio_root / entry['filename']
        for g in groups
        for entry in g.entries
    }

    def build(_: dict[str, str]) -> None:
        for name, target in links.items():
            path = link_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.unlink(missing_ok=True)
            path.symlink_to(target)

    return link_dir, Step(f'audio-links-{link_dir.name} ({len(links)} symlinks)', call=build)


def chunks(order: Sequence[str], size: int) -> list[tuple[str, ...]]:
    """``order`` cut into consecutive groups of ``size`` (the last may be shorter)."""
    return [tuple(order[i : i + size]) for i in range(0, len(order), size)]


def all_recordings(groups: Iterable[Group]) -> list[str]:
    """Recording ids of all groups, in group order."""
    return [e['recording_id'] for g in groups for e in g.entries]
