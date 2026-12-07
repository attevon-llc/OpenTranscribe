"""Shared plumbing of the live golden generators: arguments, deterministic JSON, ``--check``.

A golden is written with a fixed layout and no timestamp, so regenerating on an unchanged
reference and generator gives the same bytes; ``--check`` regenerates in memory and diffs against
the files on disk, which is how the committed goldens are kept from rotting.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import refs
import threadpoolctl


def _inline(value: list[Any]) -> bool:
    """Whether a list is rows of scalars (or a flat list), which is written on one line."""
    return not any(
        isinstance(x, dict) or (isinstance(x, list) and any(isinstance(y, (dict, list)) for y in x))
        for x in value
    )


def _dump(value: Any, level: int) -> str:
    pad = ' ' * (level + 1)
    if isinstance(value, dict):
        if not value:
            return '{}'
        items = [
            f'{pad}{json.dumps(k, ensure_ascii=False)}: {_dump(v, level + 1)}'
            for k, v in value.items()
        ]
        return '{\n' + ',\n'.join(items) + '\n' + ' ' * level + '}'
    if isinstance(value, list):
        if not value or _inline(value):
            return json.dumps(value, ensure_ascii=False)
        return (
            '[\n' + ',\n'.join(pad + _dump(v, level + 1) for v in value) + '\n' + ' ' * level + ']'
        )
    return json.dumps(value, ensure_ascii=False)


def dumps(doc: dict[str, Any]) -> str:
    """Returns the canonical text of a golden.

    Objects are indented one space per level; lists of scalars (and rows of them) sit on one line;
    keys keep their insertion order; the text ends with a newline.
    """
    return _dump(doc, 0) + '\n'


def parser(description: str, default_out: Path) -> argparse.ArgumentParser:
    """Returns the argument parser every generator shares."""
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument('--refs-dir', type=Path, default=refs.DEFAULT_REFS_DIR)
    ap.add_argument('--out', type=Path, default=default_out, help='directory the goldens go to')
    ap.add_argument(
        '--check', action='store_true', help='diff against the files on disk, write nothing'
    )
    return ap


def finish(docs: dict[str, dict[str, Any]], out: Path, check: bool, regenerate: str) -> int:
    """Writes ``docs`` (file name to document) under ``out``, or with ``check`` diffs them.

    Returns:
        0 when written or identical; 1 when ``check`` finds a stale or missing file.
    """
    stale = []
    for name, doc in docs.items():
        text = dumps(doc)
        path = out / name
        if check:
            if not path.is_file() or path.read_text(encoding='utf-8') != text:
                stale.append(name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            print(f'wrote {path}')
    if stale:
        print(
            f'stale or missing goldens: {", ".join(stale)}\nregenerate with: {regenerate}',
            file=sys.stderr,
        )
        return 1
    return 0


def main(
    description: str,
    default_out: Path,
    build: Callable[[Path], dict[str, dict[str, Any]]],
    regenerate: str,
    argv: list[str] | None = None,
) -> int:
    """Runs one generator: reads the shared arguments, builds its goldens and writes or checks them.

    Args:
        description: The generator's ``--help`` text (its module docstring).
        default_out: Where the goldens go unless ``--out`` says otherwise.
        build: Builds the documents (file name to document) from the references directory.
        regenerate: The command that regenerates these goldens, printed when ``--check`` fails.
        argv: The arguments; ``None`` reads ``sys.argv``.

    Returns:
        0 when written or identical; 1 when ``--check`` finds a stale or missing file; 2 when a
        pinned reference is missing or does not match ``refs.toml`` (nothing is written then).
    """
    args = parser(description, default_out).parse_args(argv)
    try:
        docs = build(args.refs_dir)
    except refs.RefError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return finish(docs, args.out, args.check, regenerate)


def import_file(name: str, path: Path) -> ModuleType:
    """Imports the unmodified source file ``path`` as module ``name``."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise refs.RefError(f'cannot import {path}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def f32(x: float) -> float:
    """Rounds ``x`` to the float32 nearest it, as a Python float (an exact decimal of the f32)."""
    import numpy as np

    return float(np.float32(x))


def deterministic() -> None:
    """Makes the numeric libraries single-threaded and deterministic, for the process.

    BLAS and OpenMP pools are limited to one thread (a parallel reduction can change the last bit
    of a sum), and torch, if it is imported, is set to deterministic algorithms on one thread. The
    generators read local files only; fetching the references is ``fetch_refs.py``'s job.
    """
    threadpoolctl.threadpool_limits(limits=1)
    torch = sys.modules.get('torch')
    if torch is not None:
        torch.use_deterministic_algorithms(True)
        torch.set_num_threads(1)
