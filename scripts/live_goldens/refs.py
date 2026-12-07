"""Pins of the reference implementations the live goldens are generated from.

``refs.toml`` names each reference by repository and full commit and every file by sha256. A
generator asks :func:`reference_root` for a reference and gets a directory only when every pinned
file in it hashes to the pinned value; otherwise :class:`RefError` names the file, so a generator
can never run against a reference that is not the pinned one. :func:`fetch` downloads the files
from the commit's raw URLs into the same layout.
"""

from __future__ import annotations

import hashlib
import sys
import tomllib
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
REFS_TOML = HERE / 'refs.toml'
DEFAULT_REFS_DIR = REPO / '.claude' / 'tmp' / 'live-refs'
RAW_URL = 'https://raw.githubusercontent.com/{repo}/{commit}/{path}'
FETCH_TIMEOUT_S = 30.0


class RefError(Exception):
    """A reference file is missing or is not the pinned one."""


def load_refs(path: Path = REFS_TOML) -> dict[str, dict[str, Any]]:
    """Returns the ``[ref.<id>]`` tables of ``refs.toml``, keyed by id."""
    with path.open('rb') as fh:
        doc = tomllib.load(fh)
    if doc.get('schema') != 'ot-live-refs/v1':
        raise RefError(f'{path}: unknown schema {doc.get("schema")!r}')
    return dict(doc['ref'])


def sha256_file(path: Path) -> str:
    """Returns the hex sha256 of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reference_root(
    ref_id: str, refs_dir: Path = DEFAULT_REFS_DIR, refs_toml: Path = REFS_TOML
) -> Path:
    """Returns the directory holding reference ``ref_id``, after checking every pinned file.

    Raises:
        RefError: A pinned file is absent or its sha256 differs from ``refs.toml``.
    """
    ref = load_refs(refs_toml)[ref_id]
    root = refs_dir / ref_id
    for rel, want in ref['files'].items():
        file = root / rel
        if not file.is_file():
            raise RefError(f'{ref_id}: {rel} is missing under {root}; run fetch_refs.py')
        got = sha256_file(file)
        if got != want:
            raise RefError(f'{ref_id}: {rel} has sha256 {got}, refs.toml pins {want}')
    return root


def fetch(ref_id: str, refs_dir: Path = DEFAULT_REFS_DIR, refs_toml: Path = REFS_TOML) -> Path:
    """Downloads the pinned files of ``ref_id`` into ``refs_dir`` and verifies them."""
    ref = load_refs(refs_toml)[ref_id]
    for rel in ref['files']:
        url = RAW_URL.format(repo=ref['repo'], commit=ref['commit'], path=rel)
        resp = httpx.get(url, timeout=FETCH_TIMEOUT_S, follow_redirects=True)
        resp.raise_for_status()
        target = refs_dir / ref_id / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(resp.content)
    return reference_root(ref_id, refs_dir, refs_toml)


NUMERIC_LIBRARIES = ('numpy', 'scipy', 'torch', 'pyannote.core')


def versions() -> dict[str, str]:
    """The Python minor version and the version of each numeric library already imported."""
    found = {'python': f'{sys.version_info.major}.{sys.version_info.minor}'}
    for name in NUMERIC_LIBRARIES:
        module = sys.modules.get(name)
        if module is not None:
            found[name] = str(module.__version__).split('+')[0]
    return found


def provenance(
    ref_ids: list[str],
    generator: Path,
    command: str,
    seeds: dict[str, Any],
    inputs: list[Path] | None = None,
    refs_toml: Path = REFS_TOML,
) -> dict[str, Any]:
    """Returns the header every golden carries.

    The pins it was made from, the generator and its hash, the library versions (of whatever the
    generator has imported so far, so call it after the imports), the seeds, the input files with
    their hashes, and the command line that regenerates it.
    """
    refs = load_refs(refs_toml)
    return {
        'references': {
            i: {
                'repo': refs[i]['repo'],
                'commit': refs[i]['commit'],
                'licence': refs[i]['licence'],
                'files': dict(refs[i]['files']),
            }
            for i in ref_ids
        },
        'generator': {
            'path': generator.relative_to(REPO).as_posix(),
            'sha256': sha256_file(generator),
        },
        'versions': versions(),
        'seeds': seeds,
        'inputs': [
            {'path': f.relative_to(REPO).as_posix(), 'sha256': sha256_file(f)} for f in inputs or []
        ],
        'command': command,
    }
