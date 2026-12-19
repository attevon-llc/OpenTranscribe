"""Shared by the Python oracles (``oracle_<model>.py``): paths, pinned snapshots, outputs and timings.

Every oracle runs on the CPU in FP32 with the app's production policy and writes, into its cache
directory (``<work>/oracle/<model>/<key>/``): ``outputs.json`` (structured results), optionally
``tensors.safetensors`` (vectors), ``run.json`` (versions, thread count, timings, input and model
identities) and ``MANIFEST.sha256``. The key is a sha256 over the input files, the pinned model
revision, the oracle script and ``--limit``, so a rerun with nothing changed is a cache hit and a
changed input can never reuse a stale output (plan section 5.1).

Standard library at import time (``--help`` works without torch); ``bootstrap_app`` makes the
backend importable the way the unit tests do: ``TESTING=1`` stops ``Settings`` reading a ``.env``
file (secrets are never read) and ``TEMP_DIR`` keeps it from creating ``/app/temp``.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import sys
import time
from collections.abc import Callable, Iterable
from importlib import metadata
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parity_common import (
    BACKEND,
    FIXTURES,
    REPO,
    SETS_MANIFEST,
    dump_json,
    inputs_dir,
    load_json,
    oracle_dir,
    refuse_forbidden_gpu,
    sha256_file,
    work_dir,
    write_manifest,
)

FIXTURES_DIR = FIXTURES
#: What a ``compute`` callback returns: ``(outputs, tensors or None, extra run fields)``.
OracleResult = tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]
TEXT_CAP = 2000  # characters of a turn the app scores or analyses per call (detectors' _MAX_CHARS)


def bootstrap_app() -> None:
    """Make ``import app...`` work without a ``.env``, a database or a writable ``/app``."""
    os.environ.setdefault('TESTING', '1')
    os.environ.setdefault('TEMP_DIR', str(work_dir() / 'tmp'))
    os.environ.setdefault('HF_HUB_OFFLINE', '1')
    os.environ.setdefault('HF_HOME', str(work_dir() / 'hf-home'))
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))


def model_entry(model_id: str) -> dict[str, Any]:
    """Return the manifest entry for ``model_id`` or exit if it is unknown."""
    for entry in load_json(SETS_MANIFEST)['models']:
        if entry['id'] == model_id:
            entry_dict: dict[str, Any] = entry
            return entry_dict
    raise SystemExit(f'unknown model id {model_id!r}; see the models in {SETS_MANIFEST}')


def snapshot(model_id: str) -> Path:
    """The pinned revision's directory in the private cache filled by ``fetch_models.py``."""
    entry = model_entry(model_id)
    repo = 'models--' + entry['repo'].replace('/', '--')
    path = work_dir() / 'hf-home' / 'hub' / repo / 'snapshots' / entry['revision']
    if not path.is_dir():
        raise SystemExit(
            f'{model_id}: {path} missing; run scripts/bench/model_parity/fetch_models.py'
        )
    return cast(Path, path)


def base_parser(description: str) -> argparse.ArgumentParser:
    """Return the argument parser shared by the oracle scripts, using ``description`` for help."""
    parser = argparse.ArgumentParser(description=description.split('\n')[0], epilog=description)
    parser.add_argument('--out', type=Path, help='output directory (default: the cache directory)')
    parser.add_argument('--limit', type=int, default=0, help='first N inputs only (smoke runs)')
    parser.add_argument('--threads', type=int, default=4, help='torch intra-op threads (default 4)')
    parser.add_argument('--force', action='store_true', help='recompute even on a cache hit')
    return parser


def limited(items: list[Any], limit: int) -> list[Any]:
    """Return the first ``limit`` items, or all of them when ``limit`` is zero."""
    return items[:limit] if limit else items


def read_inputs(*patterns: str) -> list[Path]:
    """Input files by glob under the inputs directory; a pattern matching nothing is an error."""
    paths: list[Path] = []
    for pattern in patterns:
        found = sorted(inputs_dir().glob(pattern))
        if not found:
            raise SystemExit(
                f'no input matches {pattern!r}; run scripts/bench/model_parity/build_sets.py'
            )
        paths += found
    return paths


def turn_texts(doc_ids: Iterable[str] | None = None) -> list[dict[str, str]]:
    """Every speaker turn of E21-5 and B3 as ``{id, text}`` (the text-model inputs)."""
    out: list[dict[str, str]] = []
    e21_5 = load_json(inputs_dir() / 'e21_5.json')['ids']
    for file_id in doc_ids or e21_5:
        out.extend(
            {'id': f'e21-{file_id}#{turn["idx"]}', 'text': turn['text']}
            for turn in load_json(inputs_dir() / 'e21' / f'{file_id}.json')['turns']
        )
    for name in ('karpathy', 'ES2004a', 'IS1009a'):
        out.extend(
            {'id': f'b3-{name}#{turn["idx"]}', 'text': turn['text']}
            for turn in load_json(inputs_dir() / 'b3' / f'{name}.json')['turns']
        )
    return out


def chunked(units: list[dict[str, str]], size: int) -> list[dict[str, Any]]:
    """Split each unit's text every ``size`` characters, as the detectors' analyse loops do."""
    out: list[dict[str, Any]] = []
    for unit in units:
        text = unit['text']
        if not text or not text.strip():
            continue
        out.extend(
            {'id': f'{unit["id"]}@{base}', 'base': base, 'text': text[base : base + size]}
            for base in range(0, len(text), size)
        )
    return out


def cache_key(inputs: list[Path], model_id: str | None, script: str, extra: dict[str, Any]) -> str:
    """sha256 over everything the output depends on."""
    parts = {
        'inputs': [sha256_file(p) for p in inputs],
        'model': (model_entry(model_id)['revision'] if model_id else None),
        'script': sha256_file(Path(script)),
        'extra': extra,
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def versions() -> dict[str, str]:
    """Return the Python and library versions to record with the oracle output."""
    out = {'python': platform.python_version()}
    for module in ('torch', 'transformers', 'sentence_transformers', 'gliner', 'spacy', 'numpy'):
        try:
            out[module] = __import__(module).__version__
        except ImportError:
            continue
    with contextlib.suppress(metadata.PackageNotFoundError):
        out['presidio-analyzer'] = metadata.version('presidio-analyzer')
    return out


def _label(path: Path) -> str:
    """A path as the run record names it: relative to the inputs directory or the repo."""
    for root in (inputs_dir(), REPO):
        if path.is_relative_to(root):
            return path.relative_to(root).as_posix()
    return path.as_posix()


def run_cached(
    *,
    oracle: str,
    model_id: str | None,
    inputs: list[Path],
    script: str,
    args: argparse.Namespace,
    compute: Callable[[], OracleResult],
) -> Path:
    """Run ``compute`` unless the cache holds this key; write the outputs and return the directory.

    ``compute`` returns ``(outputs, tensors, extra_run_fields)``; tensors are numpy arrays saved
    as safetensors. Forbidden GPUs are refused before anything runs.
    """
    refuse_forbidden_gpu()
    key = cache_key(inputs, model_id, script, {'limit': args.limit})
    out = args.out or oracle_dir(oracle if model_id is None else model_id, key)
    if (out / 'MANIFEST.sha256').exists() and not args.force:
        print(f'cache hit: {out}')
        print(f'ORACLE_DIR={out}')
        return cast(Path, out)
    started = time.perf_counter()
    outputs, tensors, extra = compute()
    elapsed = time.perf_counter() - started
    out.mkdir(parents=True, exist_ok=True)
    dump_json(out / 'outputs.json', outputs)
    if tensors:
        from safetensors.numpy import save_file

        save_file(tensors, str(out / 'tensors.safetensors'))
    dump_json(
        out / 'run.json',
        {
            'oracle': oracle,
            'model': model_entry(model_id) if model_id else None,
            'cache_key': key,
            'inputs': {_label(p): sha256_file(p) for p in inputs},
            'limit': args.limit,
            'threads': args.threads,
            'versions': versions(),
            'wall_seconds': round(elapsed, 3),
            'loadavg_at_end': os.getloadavg()[0],
            **extra,
        },
    )
    write_manifest(out)
    print(f'wrote {out} in {elapsed:.1f}s')
    print(f'ORACLE_DIR={out}')
    return cast(Path, out)


def set_threads(count: int) -> None:
    """Set the number of torch intra-op threads."""
    import torch

    torch.set_num_threads(count)
