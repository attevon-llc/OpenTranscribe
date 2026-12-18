#!/usr/bin/env python3
"""Generate or verify ``engine/config/models.gen.json``, the engine's model descriptors.

The descriptors (schema ``ot-engine-models/v1``, read by ``ot-engine-asr/src/descriptors.rs``)
are generated from the one Python catalog, ``backend/app/core/local_asr_catalog.py``, so the
engine and the app never keep two lists of models.

    python3 scripts/build/generate-engine-model-catalog.py --write   # regenerate the file
    python3 scripts/build/generate-engine-model-catalog.py --check   # verify it (pre-commit and CI)

``--check`` fails when the file differs from what the catalog generates, when a catalog entry's
``repo_id`` or ``revision`` differs from the ``engine/models/manifest.toml`` set of the same
``engine_id``, or when an entry the engine serves (``engine_served``) has no set (its own, or
for a natively served model its ``-native`` set). An entry the
native runtime serves (``native_source``) is checked the same way against the set
``<engine_id>-native``, which pins the checkpoint ``ot-engine models export-whisper`` converts. A
``-native`` set marked ``optional`` may exist for a model the catalog does not offer yet.
The file hashes are the manifest's job and are not read here, except the licence file's: the
catalog's ``acceptance_required`` and ``licence_sha256`` must equal the manifest's ``[acceptance]``
table (of the ``-native`` set for a natively served model) and the pinned hash of the file it
names (the licence version, plan D15).

The output is the standard-library ``json`` module with sorted keys and a fixed indent, so it is
byte-stable and no serialiser is hand-written. Needs no running stack and no installed packages.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from types import ModuleType

REPO = Path(__file__).resolve().parents[2]
SCHEMA = 'ot-engine-models/v1'
GENERATED = REPO / 'engine' / 'config' / 'models.gen.json'
MANIFEST = REPO / 'engine' / 'models' / 'manifest.toml'


def _catalog() -> ModuleType:
    """The catalog module, imported from the repository (it is stdlib only, so no venv)."""
    sys.path.insert(0, str(REPO / 'backend'))
    from app.core import local_asr_catalog

    return local_asr_catalog


def descriptor(model: Any) -> dict[str, Any]:
    """The ``ot-engine-models/v1`` object of one catalog entry."""
    return {
        'engine_id': model.engine_id,
        'catalog_id': model.id,
        'repo_id': model.repo_id,
        'family': model.family,
        'runtimes': list(model.runtimes),
        'tier': model.tier,
        'languages': model.languages if isinstance(model.languages, str) else list(model.languages),
        'tasks': list(model.tasks),
        'english_only': model.english_only,
        'timestamp_grid_ms': model.timestamp_grid_ms,
        'timing_offset_ms': model.timing_offset_ms,
        'word_normaliser': model.word_normaliser,
        'licence': {
            'id': model.licence_id,
            'commercial_use': model.commercial_use,
            'acceptance_required': model.acceptance_required,
            'url': model.licence_url,
        },
    }


def render(models: tuple[Any, ...]) -> str:
    """The file text for ``models``: catalog order, sorted keys, trailing newline."""
    document = {'schema': SCHEMA, 'models': [descriptor(m) for m in models]}
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + '\n'


def manifest_problems(models: tuple[Any, ...], manifest: dict) -> list[str]:
    """Disagreements between the catalog's pins and the manifest's sets of the same engine id."""
    sets = manifest.get('sets', {})
    found: list[str] = []
    for model in models:
        section = sets.get(model.engine_id)
        if section is None:
            # A model the native runtime serves is served from its `-native` set, which
            # native_problems checks; it needs no CTranslate2 set of its own.
            native = getattr(model, 'native_source', None) is not None
            if model.engine_served and not (native and f'{model.engine_id}-native' in sets):
                found.append(
                    f'{model.engine_id}: served by the engine but has no manifest set '
                    f'in {MANIFEST.relative_to(REPO)}'
                )
            continue
        for field, wanted in (('repository', model.repo_id), ('revision', model.revision)):
            if section.get(field) != wanted:
                found.append(
                    f'{model.engine_id}: manifest {field} {section.get(field)!r} differs '
                    f"from the catalog's {wanted!r}"
                )
    return found + acceptance_problems(models, sets) + native_problems(models, sets)


def acceptance_problems(models: tuple[Any, ...], sets: dict) -> list[str]:
    """Disagreements between the catalog's licence acceptance and the manifest's (D15).

    The manifest decides: a set with an ``[acceptance]`` table needs acceptance, and the sha256
    of the file it names is the licence version, which the catalog repeats for the application.
    """
    found: list[str] = []
    for model in models:
        section = sets.get(model.engine_id)
        if section is None and getattr(model, 'native_source', None) is not None:
            # A natively served model is pulled through its `-native` set, which carries the table.
            section = sets.get(f'{model.engine_id}-native')
        table = (section or {}).get('acceptance')
        if section is None:
            if model.acceptance_required:
                found.append(f'{model.engine_id}: needs acceptance but has no manifest set')
            continue
        if bool(table) != model.acceptance_required:
            found.append(
                f"{model.engine_id}: the catalog's acceptance_required={model.acceptance_required} "
                f"differs from the manifest's ({'has' if table else 'has no'} [acceptance] table)"
            )
            continue
        if not table:
            continue
        pinned = {f['name']: f.get('sha256') for f in section.get('files', [])}
        if pinned.get(table.get('file')) != model.licence_sha256:
            found.append(
                f'{model.engine_id}: catalog licence_sha256 {model.licence_sha256!r} differs '
                f"from the manifest's pinned {table.get('file')!r} "
                f'({pinned.get(table.get("file"))!r})'
            )
    return found


def native_problems(models: tuple[Any, ...], sets: dict) -> list[str]:
    """Disagreements between each ``native_source`` and its ``<engine_id>-native`` set."""
    found: list[str] = []
    for model in models:
        source = getattr(model, 'native_source', None)
        name = f'{model.engine_id}-native'
        if source is None:
            # An `optional` set is built but not offered yet (the light Whisper tier before its
            # measurement): a default install does not pull it and no row serves it.
            if name in sets and not sets[name].get('optional'):
                found.append(
                    f'{name}: a manifest set for a model the catalog does not serve natively'
                )
            continue
        section = sets.get(name)
        if section is None:
            found.append(f'{model.engine_id}: served natively but has no manifest set {name}')
            continue
        for field, wanted in zip(('repository', 'revision'), source, strict=True):
            if section.get(field) != wanted:
                found.append(
                    f'{name}: manifest {field} {section.get(field)!r} differs '
                    f"from the catalog's native source {wanted!r}"
                )
    return found


def problems(models: tuple[Any, ...] | None = None) -> list[str]:
    """Everything ``--check`` reports; empty when the tree is consistent."""
    models = _catalog().LOCAL_ASR_MODELS if models is None else models
    found: list[str] = []
    current = GENERATED.read_text(encoding='utf-8') if GENERATED.exists() else ''
    if current != render(models):
        found.append(
            f'{GENERATED.relative_to(REPO)} is out of date: '
            'run python3 scripts/build/generate-engine-model-catalog.py --write'
        )
    manifest = tomllib.loads(MANIFEST.read_text(encoding='utf-8'))
    return found + manifest_problems(models, manifest)


def main(argv: list[str] | None = None) -> int:
    """Write or check the generated engine model catalog.

    Returns:
        Process exit code; non-zero when the catalog is stale or invalid.
    """
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--write', action='store_true', help='regenerate the descriptor file')
    mode.add_argument('--check', action='store_true', help='verify it; exit 1 on any problem')
    args = parser.parse_args(argv)
    if args.write:
        GENERATED.write_text(render(_catalog().LOCAL_ASR_MODELS), encoding='utf-8')
        print(f'wrote {GENERATED.relative_to(REPO)}')
        return 0
    found = problems()
    for line in found:
        print(f'ERROR: {line}', file=sys.stderr)
    return 1 if found else 0


if __name__ == '__main__':
    raise SystemExit(main())
