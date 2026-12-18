#!/usr/bin/env python3
"""Convert a model to what the Rust runtimes read: safetensors weights and a ``tokenizer.json``.

    python -I scripts/bench/model_parity/convert_for_mirror.py inventory
    python -I scripts/bench/model_parity/convert_for_mirror.py convert MODEL_ID --out DIR
    python -I scripts/bench/model_parity/convert_for_mirror.py verify DIR

Project decision (2026-12-05): a converted model is hosted in the project's Hugging Face org only
where its licence permits redistributing modified weights (the manifest's ``redistribution`` and
``hosting`` fields); otherwise the installer downloads the original and runs this same conversion on
the user's machine. Both paths run this code, so both produce the same bytes and the same sha256,
recorded in ``convert.json`` together with the library versions that determine them.

- ``inventory``: per model of ``docs/results/benchmark-corpus/model_parity_sets.json``, whether the pinned
  snapshot (the private cache of ``fetch_models.py``) has safetensors weights and a
  ``tokenizer.json``, and what ``convert`` would do. Offline.
- ``convert``: ``pytorch_model.bin`` to ``model.safetensors`` where the repo has no safetensors, read
  with ``torch.load(weights_only=True)`` (a pickle that needs more than tensors is refused, never
  executed); ``tokenizer.json`` written from the fast tokenizer where the repo has none; every other
  file the runtime reads is copied unchanged; ``convert.json`` and ``MANIFEST.sha256`` describe the
  result. A hosted model also gets a ``NOTICE`` with the manifest's attribution text.
- ``verify``: recompute the sha256 of every file against ``convert.json``.

``torch`` and ``transformers`` are imported inside the functions that need them, so ``--help`` and
the inventory work without them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parity_common import SETS_MANIFEST, dump_json, load_json, sha256_file, work_dir

# Files a runtime reads (config, tokenizer, pooling and head definitions, feature extractor).
COPY_NAMES = {
    'config.json', 'generation_config.json', 'special_tokens_map.json', 'tokenizer_config.json',
    'preprocessor_config.json', 'modules.json', 'sentence_bert_config.json',
    'config_sentence_transformers.json', 'gliner_config.json', 'vocab.txt', 'vocab.json',
    'merges.txt', 'added_tokens.json', 'sentencepiece.bpe.model', 'spm.model', 'unigram.json',
}  # fmt: skip # hand-aligned literal layout
COPY_DIRS = ('1_Pooling', '2_Dense')


def snapshot_dir(model: dict[str, Any]) -> Path:
    """Return the local Hugging Face snapshot directory of a manifest model."""
    repo = 'models--' + model['repo'].replace('/', '--')
    return cast(Path, work_dir() / 'hf-home' / 'hub' / repo / 'snapshots' / model['revision'])


def has_safetensors(directory: Path) -> bool:
    """Return whether ``directory`` holds ``model.safetensors``."""
    return (directory / 'model.safetensors').exists()


def has_tokenizer_json(directory: Path) -> bool:
    """Return whether ``directory`` holds ``tokenizer.json``."""
    return (directory / 'tokenizer.json').exists()


def inventory_rows(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per model: what the snapshot has and the conversion steps it needs."""
    rows = []
    for model in models:
        directory = snapshot_dir(model)
        if not directory.is_dir():
            rows.append({'id': model['id'], 'repo': model['repo'], 'snapshot': False})
            continue
        steps = []
        if not has_safetensors(directory) and (directory / 'pytorch_model.bin').exists():
            steps.append('pickle-to-safetensors')
        needs_tokenizer = (directory / 'config.json').exists() and model['id'] not in AUDIO_MODELS
        if (
            needs_tokenizer
            and not has_tokenizer_json(directory)
            and model['id'] != 'deberta-v3-small'
        ):
            steps.append('write-tokenizer-json')
        rows.append(
            {
                'id': model['id'],
                'repo': model['repo'],
                'snapshot': True,
                'safetensors': has_safetensors(directory),
                'tokenizer_json': has_tokenizer_json(directory),
                'steps': steps,
                'hosting': model['hosting'],
            }
        )
    return rows


AUDIO_MODELS = {'gender', 'silero-vad-v6'}


def pickle_to_safetensors(source: Path, target: Path) -> dict[str, Any]:
    """``pytorch_model.bin`` to safetensors, tensors only, verified by reading the result back.

    ``torch.load(weights_only=True)`` (PyTorch docs, "Serialization semantics", the restricted
    unpickler) refuses any pickle that needs more than tensors and plain containers. Tensors that
    share storage are cloned, because safetensors forbids aliases.
    """
    import torch
    from safetensors.torch import load_file, save_file

    state = torch.load(source, map_location='cpu', weights_only=True)
    if not isinstance(state, dict) or not all(isinstance(v, torch.Tensor) for v in state.values()):
        raise ValueError(f'{source.name}: not a flat state dict of tensors')
    tensors = {k: v.detach().contiguous().clone() for k, v in state.items()}
    save_file(tensors, str(target), metadata={'format': 'pt'})
    back = load_file(str(target))
    if back.keys() != tensors.keys() or any(not torch.equal(back[k], tensors[k]) for k in tensors):
        raise ValueError(f'{target.name}: read-back differs from the pickle')
    return {'tensors': len(tensors), 'dtypes': sorted({str(v.dtype) for v in tensors.values()})}


def write_tokenizer_json(source_dir: Path, target: Path) -> dict[str, Any]:
    """``tokenizer.json`` from the repo's own tokenizer files via the fast tokenizer."""
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(str(source_dir), use_fast=True, local_files_only=True)
    if not getattr(tokenizer, 'is_fast', False):
        raise ValueError(f'{source_dir}: no fast tokenizer, cannot write tokenizer.json')
    tokenizer.backend_tokenizer.save(str(target))
    return {'class': type(tokenizer).__name__, 'vocab_size': len(tokenizer)}


def convert(model: dict[str, Any], source: Path, out: Path) -> dict[str, Any]:
    """Convert one model snapshot into ``out``; return the ``convert.json`` document."""
    out.mkdir(parents=True, exist_ok=True)
    steps: dict[str, Any] = {}
    if has_safetensors(source):
        shutil.copyfile(source / 'model.safetensors', out / 'model.safetensors')
        steps['weights'] = 'copied model.safetensors unchanged'
    elif (source / 'pytorch_model.bin').exists():
        steps['weights'] = pickle_to_safetensors(
            source / 'pytorch_model.bin', out / 'model.safetensors'
        )
    for name in sorted(COPY_NAMES):
        if (source / name).exists():
            shutil.copyfile(source / name, out / name)
    for directory in COPY_DIRS:
        if (source / directory).is_dir():
            shutil.copytree(source / directory, out / directory, dirs_exist_ok=True)
    if has_tokenizer_json(source):
        shutil.copyfile(source / 'tokenizer.json', out / 'tokenizer.json')
    elif model['id'] not in AUDIO_MODELS:
        steps['tokenizer'] = write_tokenizer_json(source, out / 'tokenizer.json')
    if model['hosting'] == 'hf-mirror':
        (out / 'NOTICE').write_text(
            f'{model["repo"]} @ {model["revision"]}\nLicence: {model["licence"]} '
            f'({model["licence_source"]})\n{model.get("notice", "")}\n',
            encoding='utf-8',
        )
    files = {
        p.relative_to(out).as_posix(): sha256_file(p)
        for p in sorted(out.rglob('*'))
        if p.is_file() and p.name not in ('convert.json', 'MANIFEST.sha256')
    }
    doc = {
        'schema': 'ot-model-convert/v1',
        'model': model['id'],
        'source': {'repo': model['repo'], 'revision': model['revision']},
        'licence': model['licence'],
        'redistribution': model['redistribution'],
        'hosting': model['hosting'],
        'steps': steps,
        'versions': _versions(),
        'files': files,
        'sha256': hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
    }
    dump_json(out / 'convert.json', doc)
    (out / 'MANIFEST.sha256').write_text(
        ''.join(f'{digest}  {name}\n' for name, digest in sorted(files.items())), encoding='utf-8'
    )
    return doc


def _versions() -> dict[str, str]:
    out = {}
    for module in ('torch', 'safetensors', 'transformers', 'tokenizers'):
        try:
            out[module] = __import__(module).__version__
        except ImportError:
            continue
    return out


def verify(directory: Path) -> list[str]:
    """Differences between ``convert.json`` and the files on disk (empty when they agree)."""
    doc = load_json(directory / 'convert.json')
    problems = []
    for name, digest in doc['files'].items():
        path = directory / name
        if not path.exists():
            problems.append(f'{name}: missing')
        elif sha256_file(path) != digest:
            problems.append(f'{name}: sha256 differs')
    return problems


def main() -> int:
    """Run the inventory, convert or verify subcommand and return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0], epilog=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('inventory', help='which models lack safetensors or tokenizer.json')
    conv = sub.add_parser('convert', help='convert one model')
    conv.add_argument('model')
    conv.add_argument('--out', type=Path, required=True)
    ver = sub.add_parser('verify', help='check a converted directory against its convert.json')
    ver.add_argument('directory', type=Path)
    args = parser.parse_args()
    models = load_json(SETS_MANIFEST)['models']
    if args.command == 'inventory':
        for row in inventory_rows(models):
            print(json.dumps(row, sort_keys=True))
        return 0
    if args.command == 'verify':
        problems = verify(args.directory)
        print('\n'.join(problems) or 'ok')
        return 1 if problems else 0
    chosen = [m for m in models if m['id'] == args.model]
    if not chosen:
        parser.error(f'unknown model id {args.model!r}')
    doc = convert(chosen[0], snapshot_dir(chosen[0]), args.out)
    print(f'{doc["model"]}: {len(doc["files"])} files, sha256 {doc["sha256"]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
