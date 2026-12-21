"""The per-file content-hash cache of the commit guards.

An entry is reused only when its digest matches the file's content (and the job's other
arguments) and the cache's stamp matches everything else a result depends on: the guards' own code,
their configuration and the tool. It holds what one file yields, never a verdict on the tree: each
run joins the per-file results and compares them with the baseline on disk. The cache only saves
work: a damaged or foreign cache is an empty one, and a write that fails is ignored.

It is read and written only inside a pre-commit hook. CI, ``safe-precommit.sh --all-files``, a
guard run by hand or by ``scripts/dev/lane-check.sh``, and ``OT_GUARD_CACHE=0`` (which
``release.sh`` and ``ot-pipeline`` export) check everything. A bare ``pre-commit run --all-files``
outside CI still uses it.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _ast_scan

CACHE_DIR = '.cache/ot-guards'
_GUARDS = Path(__file__).resolve().parent


def enabled() -> bool:
    """True inside a pre-commit hook that is neither CI nor a whole-tree gate run."""
    env = os.environ
    return (
        env.get('PRE_COMMIT') == '1'
        and not env.get('CI')
        and not env.get('OT_PRECOMMIT_ALL_FILES')
        and env.get('OT_GUARD_CACHE') != '0'
    )


def digest(*parts: bytes | str) -> str:
    """sha256 over ``parts``, each prefixed by its length so no two lists of parts collide."""
    total = hashlib.sha256()
    for part in parts:
        data = part.encode() if isinstance(part, str) else part
        total.update(f'{len(data)}:'.encode())
        total.update(data)
    return total.hexdigest()


def guard_code() -> str:
    """Digest of every guard source and of the interpreter: any change empties the caches."""
    parts: list[bytes | str] = [sys.version]
    for path in sorted(_GUARDS.rglob('*.py')):
        parts += [path.relative_to(_GUARDS).as_posix(), path.read_bytes()]
    return digest(*parts)


#: The code this process is running, read as it loads. A guard edited while it runs must not file
#: the old code's results under the new code's stamp, so ``save`` reads the sources again.
LOADED_CODE = guard_code()


def load(root: Path, name: str, stamp: str) -> dict[str, object]:
    """The entries of cache ``name`` written under ``stamp``; empty for anything else."""
    try:
        data = json.loads((root / CACHE_DIR / f'{name}.json').read_bytes())
        if data['stamp'] != stamp:
            return {}
        return dict(data['entries'])
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def save(root: Path, name: str, stamp: str, entries: dict[str, object]) -> None:
    """Replace cache ``name`` atomically; a cache that cannot be written is just not there."""
    directory = root / CACHE_DIR
    partial: Path | None = None
    try:
        if guard_code() != LOADED_CODE:
            return
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            'w', dir=directory, prefix=f'{name}.', suffix='.tmp', delete=False, encoding='utf-8'
        ) as handle:
            partial = Path(handle.name)
            # dumps, not dump: only the one-shot form uses the C encoder (vulture's facts are 13 MB).
            handle.write(json.dumps({'stamp': stamp, 'entries': entries}, separators=(',', ':')))
        partial.replace(directory / f'{name}.json')
    except OSError:
        return
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)  # already gone when the replace happened


def _same(value: Any) -> Any:
    return value


def _file_key(prefix: str, cwd: str, job: object, file: Path) -> tuple[str, str] | None:
    """(path under ``prefix``, digest of the job and its file); None when it cannot be cached.

    String arithmetic, not ``resolve`` and ``relative_to``: those cost more over the tree than
    some of the scans they would save.
    """
    text = os.fspath(file)
    full = os.path.normpath(text if text.startswith('/') else f'{cwd}/{text}')
    if not full.startswith(prefix):
        return None
    try:
        return full[len(prefix) :], digest(repr(job), file.read_bytes())
    except OSError:
        return None


def cached_map[Item, Result](
    fn: Callable[[Item], Result],
    jobs: Sequence[Item],
    *,
    name: str,
    root: Path,
    files: Sequence[Path],
    initializer: Callable[[], None] | None = None,
    encode: Callable[[Result], object] = _same,
    decode: Callable[[Any], Result] = _same,
) -> list[Result]:
    """``_ast_scan.map_files(fn, jobs)``, reusing the result of a job whose file is unchanged.

    ``files[i]`` is the one file ``fn(jobs[i])`` reads: ``fn`` must read nothing else that can
    change. ``root`` holds the cache; a file outside it is always scanned. ``encode`` and
    ``decode`` carry a result through JSON. An exception from ``fn`` propagates and nothing of
    that run is cached.
    """
    if not enabled():
        return _ast_scan.map_files(fn, jobs, initializer=initializer)
    cwd = str(Path.cwd())
    prefix = f'{Path(root).absolute()}/'
    stamp = LOADED_CODE
    old = load(root, name, stamp)
    entries: dict[str, object] = {}
    results: dict[int, Result] = {}
    keys = [_file_key(prefix, cwd, job, file) for job, file in zip(jobs, files, strict=True)]
    for index, key in enumerate(keys):
        entry = old.get(key[0]) if key else None
        if key and isinstance(entry, list) and len(entry) == 2 and entry[0] == key[1]:
            try:
                results[index] = decode(entry[1])
            except (TypeError, ValueError, KeyError, IndexError):
                continue
            entries[key[0]] = entry
    misses = [index for index in range(len(jobs)) if index not in results]
    scanned = _ast_scan.map_files(fn, [jobs[i] for i in misses], initializer=initializer)
    for index, result in zip(misses, scanned, strict=True):
        results[index] = result
        key = keys[index]
        # A file edited while it was scanned has no result for either content.
        if key and key == _file_key(prefix, cwd, jobs[index], files[index]):
            entries[key[0]] = [key[1], encode(result)]
    if misses or len(entries) != len(old):
        save(root, name, stamp, entries)
    return [results[index] for index in range(len(jobs))]
