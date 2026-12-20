#!/usr/bin/env python3
"""The model matrix of leg 2e: which engine models it runs, which of them the host has, and how a transcript is judged.

Leg 2e (``scripts/test/smoke-on-built.sh 2e``) transcribes ``backend/tests/fixtures/media/fox_speech.wav``
("the quick brown fox jumps over the lazy dog") once with each model below, on one fresh stack, and
reads the engine's ``/healthz`` afterwards. The default release legs only ever run
``whisper-large-v3-turbo``, so the small Whisper models and Parakeet were never run end to end.

This module is stdlib only. The pytest module ``tests/integration/test_engine_model_matrix.py`` and
the runner ``scripts/test/model-matrix-smoke.sh`` both read it, so the list, the paths and the
accuracy bound have one home.

A model is PRESENT when the files the engine reads are in the host cache at the path the engine's
own defaults name (``engine/config/defaults.toml``: ``models.whisper-large-v3-turbo.native.on_demand``
for Whisper, ``models.<id>.scriptrs.dir`` for Parakeet; ``/models/engine`` is the cache's ``engine``
folder). A model that is not present is NOT MEASURED: the runner exits 4 naming the sets and the
repository's own provisioning command, and nothing is downloaded here (no internet before publish:
the bytes come from this host's verified cache or the loopback mirror,
``scripts/release-tests/lib/model-mirror.py``).

Usage:
    model_matrix.py plan    --cache DIR [--models CSV] [--repo DIR]   # report; exit 4 when a model is missing
    model_matrix.py present --cache DIR [--models CSV] [--repo DIR]   # CSV of the present model ids
    model_matrix.py profile --card-name NAME                          # GPU profile of a card; exit 4 if unknown
    model_matrix.py budget  --profile NAME [--repo DIR]               # the profile's vram_budget_mb
Exit codes: 0 ok, 2 misuse, 4 not measured.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
#: Where the engine image mounts the cache; the host's cache is ``<MODEL_CACHE_DIR>/engine``.
ENGINE_MOUNT = '/models/engine'
#: The transcript ``fox_speech.wav`` carries (backend/tests/fixtures/media/README.md).
EXPECTED_TEXT = 'the quick brown fox jumps over the lazy dog'
#: Exit code of a measurement that could not be made (the smoke contract).
NOT_MEASURED = 4
#: What ``ot-engine models export-whisper`` writes, which every served Whisper model is read from.
WHISPER_EXPORT_FILES = ('manifest.json', 'weights.safetensors', 'tokenizer.json')

FACADE = 'facade'
ENGINE_JOB = 'engine-job'


@dataclass(frozen=True)
class Model:
    """One engine model of the matrix."""

    id: str
    #: ``facade``: ``POST /v1/audio/transcriptions`` with ``model=<id>``. ``engine-job``: a Jobs.Submit
    #: with ``asr.family`` and ``asr.model`` (the facade serves Whisper ids only: Parakeet is
    #: registered beside the recogniser, not in the facade's list, ot-engine-server asr/mod.rs).
    route: str
    family: str
    #: The most word errors the transcript may have, as a share of the nine reference words.
    max_wer: float

    @property
    def manifest_set(self) -> str:
        """The set ``engine/models/manifest.toml`` provisions it from."""
        return f'{self.id}-native' if self.family == 'whisper' else self.id


# The bounds are set from the model class and ARE NOT MEASURED YET: the first run on a card prints
# each model's WER, and the bound is tightened from that. Tiny and base are allowed three wrong
# words of nine (a synthetic voice on a 39M or 74M parameter model), the others two. A bound below
# one error (0.111) would make a single flipped word a failure; above 0.34 the transcript is no
# longer recognisably the sentence.
MODELS: tuple[Model, ...] = (
    Model('whisper-tiny', FACADE, 'whisper', 0.34),
    Model('whisper-base', FACADE, 'whisper', 0.34),
    Model('whisper-small', FACADE, 'whisper', 0.23),
    Model('whisper-small.en', FACADE, 'whisper', 0.23),
    Model('whisper-medium', FACADE, 'whisper', 0.23),
    Model('whisper-distil-large-v3', FACADE, 'whisper', 0.23),
    Model('parakeet-tdt-0_6b-v2', ENGINE_JOB, 'parakeet', 0.23),
    Model('parakeet-tdt-0_6b-v3', ENGINE_JOB, 'parakeet', 0.23),
)

#: nvidia-smi ``name`` pattern -> the engine profile that card gets (engine/config/profiles/).
PROFILE_BY_CARD: tuple[tuple[str, str], ...] = (
    (r'RTX 3080 Ti', 'rtx3080ti-12g'),
    (r'RTX A6000', 'a6000-48g'),
    (r'\bA10G\b', 'a10g-24g'),
    (r'\bL4\b', 'l4-24g'),
    (r'\bT4\b', 't4-16g'),
)


@dataclass(frozen=True)
class Missing:
    """A model whose files are not in the cache."""

    model: Model
    path: Path
    absent: tuple[str, ...]


def by_id(ids: Iterable[str]) -> list[Model]:
    """The models named, in the matrix order; an unknown id is a ``ValueError`` naming it."""
    wanted = [i.strip() for i in ids if i.strip()]
    known = {m.id: m for m in MODELS}
    unknown = [i for i in wanted if i not in known]
    if unknown:
        raise ValueError(f'unknown model id(s) {unknown}; the matrix has {sorted(known)}')
    return [m for m in MODELS if m.id in wanted]


def select(csv: str = '') -> list[Model]:
    """The models of a comma list, or the whole matrix when it is empty."""
    return by_id(csv.split(',')) if csv.strip() else list(MODELS)


def _toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding='utf-8'))


def _host_path(engine_path: str, cache: Path) -> Path:
    """The host path of a path under the engine's ``/models/engine`` mount."""
    if engine_path != ENGINE_MOUNT and not engine_path.startswith(ENGINE_MOUNT + '/'):
        raise ValueError(f'{engine_path!r} is not under {ENGINE_MOUNT}')
    return cache / engine_path[len(ENGINE_MOUNT) :].lstrip('/')


def export_dir(model: Model, cache: Path, repo: Path = REPO) -> Path:
    """Where the engine reads ``model``'s files, on the host."""
    models = _toml(repo / 'engine/config/defaults.toml')['models']
    if model.family == 'whisper':
        on_demand = models['whisper-large-v3-turbo']['native']['on_demand']
        if model.id not in on_demand:
            raise ValueError(f'engine/config/defaults.toml serves no on-demand model {model.id!r}')
        return _host_path(on_demand[model.id], cache)
    return _host_path(models[model.id]['scriptrs']['dir'], cache)


def required_files(model: Model, repo: Path = REPO) -> tuple[str, ...]:
    """The files the engine needs in ``model``'s directory."""
    if model.family == 'whisper':
        return WHISPER_EXPORT_FILES
    manifest = _toml(repo / 'engine/models/manifest.toml')['sets'][model.manifest_set]
    return tuple(f['name'] for f in manifest['files'])


def assess(
    cache: Path, models: Sequence[Model] = MODELS, repo: Path = REPO
) -> tuple[list[Model], list[Missing]]:
    """Split ``models`` into those the cache holds and those it does not (an empty file is absent)."""
    present: list[Model] = []
    missing: list[Missing] = []
    for model in models:
        directory = export_dir(model, cache, repo)
        absent = tuple(
            name
            for name in required_files(model, repo)
            if not (directory / name).is_file() or (directory / name).stat().st_size == 0
        )
        if absent:
            missing.append(Missing(model, directory, absent))
        else:
            present.append(model)
    return present, missing


def optional_sets(sets: Iterable[str], repo: Path = REPO) -> list[str]:
    """Of ``sets``, those a default install leaves out (``optional``), named by OT_ENGINE_OPTIONAL_SETS."""
    manifest = _toml(repo / 'engine/models/manifest.toml')['sets']
    return [s for s in sets if manifest[s].get('optional')]


def provision_command(missing: Sequence[Missing], repo: Path = REPO) -> str:
    """The repository's own command that provisions the missing sets."""
    optional = optional_sets([m.model.manifest_set for m in missing], repo)
    env = f'OT_ENGINE_OPTIONAL_SETS={",".join(optional)} ' if optional else ''
    return f'{env}./scripts/ops/download-models.sh'


def report(present: Sequence[Model], missing: Sequence[Missing], repo: Path = REPO) -> str:
    """The human report of ``assess``: one line per model, then the command when something is missing."""
    lines = [f'present      {m.id}' for m in present]
    lines += [
        f'NOT MEASURED {m.model.id}: set {m.model.manifest_set} is not provisioned '
        f'({", ".join(m.absent)} missing in {m.path})'
        for m in missing
    ]
    if missing:
        lines.append(f'provision with: {provision_command(missing, repo)}')
        lines.append(
            'bytes come from this host (no internet before publish): the verified engine cache, or '
            'the loopback mirror scripts/release-tests/lib/model-mirror.py via HF_ENDPOINT'
        )
    return '\n'.join(lines)


def profile_for_card(name: str) -> str | None:
    """The engine profile of the card nvidia-smi calls ``name``; ``None`` for a card with none."""
    for pattern, profile in PROFILE_BY_CARD:
        if re.search(pattern, name):
            return profile
    return None


def profile_budget_mb(profile: str, repo: Path = REPO) -> int:
    """``gpu.vram_budget_mb`` of a profile file."""
    path = repo / 'engine/config/profiles' / f'{profile}.toml'
    return int(_toml(path)['gpu']['vram_budget_mb'])


def normalise(text: str) -> list[str]:
    """Words of a transcript: lower case, punctuation and digits' separators dropped."""
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower().replace('\u2019', "'"))


def word_errors(reference: Sequence[str], hypothesis: Sequence[str]) -> int:
    """Word-level edit distance (substitutions, insertions and deletions each count one)."""
    previous = list(range(len(hypothesis) + 1))
    for i, ref_word in enumerate(reference, 1):
        row = [i]
        for j, hyp_word in enumerate(hypothesis, 1):
            row.append(
                min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (ref_word != hyp_word))
            )
        previous = row
    return previous[-1]


def wer(text: str, expected: str = EXPECTED_TEXT) -> float:
    """Word error rate of ``text`` against ``expected``, both normalised."""
    reference = normalise(expected)
    if not reference:
        raise ValueError('the reference text has no words')
    return word_errors(reference, normalise(text)) / len(reference)


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('plan', 'present'):
        one = sub.add_parser(name)
        one.add_argument('--cache', type=Path, required=True)
        one.add_argument('--models', default='')
        one.add_argument('--repo', type=Path, default=REPO)
    one = sub.add_parser('profile')
    one.add_argument('--card-name', required=True)
    one = sub.add_parser('budget')
    one.add_argument('--profile', required=True)
    one.add_argument('--repo', type=Path, default=REPO)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one subcommand."""
    args = _arguments(argv)
    if args.command == 'profile':
        profile = profile_for_card(args.card_name)
        if profile is None:
            print(f'no engine profile for the card {args.card_name!r}', file=sys.stderr)
            return NOT_MEASURED
        print(profile)
        return 0
    if args.command == 'budget':
        print(profile_budget_mb(args.profile, args.repo))
        return 0
    try:
        present, missing = assess(args.cache, select(args.models), args.repo)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.command == 'present':
        print(','.join(m.id for m in present))
        return 0
    print(report(present, missing, args.repo))
    return NOT_MEASURED if missing else 0


if __name__ == '__main__':
    sys.exit(main())
