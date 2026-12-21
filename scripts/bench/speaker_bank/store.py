"""On-disk layout, immutable writes, rows and the sha256 manifest of the speaker bank.

Layout (plan A.4.2), under the main checkout's git-ignored ``benchmark/speaker_bank/``::

    labels/<dataset>/<recording_id>.labels.jsonl
    sets/<key_id>/KEY.json
    sets/<key_id>/<dataset>/<recording_id>.{safetensors,rows.jsonl,rttm,hyp.json}

Vectors are safetensors, never pickle (docs: https://huggingface.co/docs/safetensors/ and the
format page https://github.com/huggingface/safetensors#format; ``safetensors.numpy.save`` /
``safe_open(..., framework="np")`` for the numpy API, header ``__metadata__`` holds string pairs).
Rows are JSONL: one canonical JSON object per line.

Nothing here overwrites: :func:`publish` writes a new file through a hard link, so an existing
path is an error unless the bytes are identical (then it is a no-op).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from parity.schema import BANK_ROWS_SCHEMA
from safetensors import safe_open
from safetensors.numpy import load_file
from safetensors.numpy import save as st_save

from speaker_bank.errors import BankError
from speaker_bank.keys import KINDS, PRIMARY_TENSOR, validate_key_document

REPO_ROOT = Path(__file__).resolve().parents[3]
CORPUS_DIR = REPO_ROOT / 'docs' / 'results' / 'benchmark-corpus'
DEFAULT_MANIFEST = CORPUS_DIR / 'speaker_bank.sha256'
DEFAULT_KEYS = CORPUS_DIR / 'speaker_bank_keys.json'
ENV_ROOT = 'OT_SPEAKER_BANK_ROOT'
STAGING = '.staging'  # never scanned, never pinned

_ROW_REQUIRED = ('row', 'kind', 'key_id', 'dataset', 'split', 'recording_id', 'recording_sha256')


def main_checkout() -> Path:
    """The main checkout (where ``benchmark/`` lives), from any worktree.

    ``OT_MAIN_CHECKOUT`` wins: the v0.7.0 image has no git (scripts/bench/run-in-v070.sh sets it).
    """
    given = os.environ.get('OT_MAIN_CHECKOUT')
    if given:
        return Path(given)
    common = subprocess.run(
        ['git', '-C', str(REPO_ROOT), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(common).parent


def default_root() -> Path:
    """``$OT_SPEAKER_BANK_ROOT``, else ``<main checkout>/benchmark/speaker_bank``."""
    env = os.environ.get(ENV_ROOT)
    return Path(env) if env else main_checkout() / 'benchmark' / 'speaker_bank'


def sha256_bytes(data: bytes) -> str:
    """Return the hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return the hex SHA-256 of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with path.open('rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def dump_json(doc: Any) -> bytes:
    """Canonical bytes of a JSON document: sorted keys, two-space indent, trailing newline."""
    return (json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + '\n').encode()


def dump_jsonl(rows: Iterable[dict[str, Any]]) -> bytes:
    """One compact, key-sorted JSON object per line."""
    return b''.join(
        (json.dumps(r, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n').encode()
        for r in rows
    )


def parse_jsonl(data: bytes) -> list[dict[str, Any]]:
    """Parse JSON Lines bytes into records, skipping blank lines."""
    return [json.loads(line) for line in data.decode().splitlines() if line.strip()]


@dataclass(frozen=True, slots=True)
class Layout:
    """Where every file of the bank lives, relative to ``root``."""

    root: Path

    def labels(self, dataset: str, recording_id: str) -> Path:
        """Return the path of a recording's labels file."""
        return self.root / 'labels' / dataset / f'{recording_id}.labels.jsonl'

    def attributes(self, dataset: str) -> Path:
        """Per-participant attributes (sex), one file per dataset, written once."""
        return self.root / 'labels' / 'attributes' / f'{dataset}.participants.jsonl'

    def key_dir(self, key_id: str) -> Path:
        """Return the directory holding one key set."""
        return self.root / 'sets' / key_id

    def key_json(self, key_id: str) -> Path:
        """Return the path of a key set's ``KEY.json``."""
        return self.key_dir(key_id) / 'KEY.json'

    def recording_file(self, key_id: str, dataset: str, recording_id: str, suffix: str) -> Path:
        """Return the path of one recording's file of the given suffix in a key set."""
        return self.key_dir(key_id) / dataset / f'{recording_id}.{suffix}'

    def relative(self, path: Path) -> str:
        """Return ``path`` relative to the bank root, with forward slashes."""
        return path.relative_to(self.root).as_posix()


def publish(layout: Layout, path: Path, data: bytes) -> bool:
    """Write ``data`` to a new ``path`` under the bank; never replace. ``True`` when written.

    The same bytes already there is a no-op (``False``); different bytes raise :class:`BankError`.
    The write goes to ``<root>/.staging`` and is published with a hard link, which fails if
    ``path`` exists, so two writers cannot race one another into an overwrite.
    """
    if path.exists():
        if path.read_bytes() == data:
            return False
        raise BankError(f'refusing to overwrite {path}: it exists with different bytes')
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = layout.root / STAGING
    staging.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=staging)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(data)
        try:
            os.link(tmp, path)
        except FileExistsError as exc:
            raise BankError(f'refusing to overwrite {path}: it appeared while writing') from exc
    finally:
        tmp.unlink(missing_ok=True)
    return True


def tensors_bytes(tensors: dict[str, np.ndarray], metadata: dict[str, str]) -> bytes:
    """Safetensors bytes of ``tensors`` with string ``metadata`` in the header, the same every time.

    ``safetensors.numpy.save`` (0.8.0) writes ``__metadata__`` in the order of a Rust ``HashMap``,
    which changes from call to call: one content had two byte forms, so :func:`publish` refused
    a re-publish of identical content about half the time and a manifest pinned whichever form
    was written first. The header's metadata is put in key order here; tensor entries are already
    ordered by the library. The format is an 8-byte little-endian header length, the JSON header
    padded with spaces, then the data (https://github.com/huggingface/safetensors#format), so the
    reordered header (same keys and values, so the same length) goes back in place.
    """
    raw = st_save({k: np.ascontiguousarray(v) for k, v in tensors.items()}, metadata=metadata)
    size = int.from_bytes(raw[:8], 'little')
    header = json.loads(raw[8 : 8 + size])
    if not header.get('__metadata__'):
        return raw
    header['__metadata__'] = dict(sorted(header['__metadata__'].items()))
    text = json.dumps(header, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    if len(text) > size:
        raise BankError(f'canonical safetensors header grew from {size} to {len(text)} bytes')
    return raw[:8] + text.ljust(size, b' ') + raw[8 + size :]


def read_tensors(path: Path) -> tuple[dict[str, np.ndarray], dict[str, str]]:
    """``(tensors, metadata)`` of a safetensors file (no pickle: the format is a JSON header + raw bytes)."""
    with safe_open(str(path), framework='np') as fh:
        metadata = dict(fh.metadata() or {})
    return load_file(str(path)), metadata


def validate_rows(
    rows: list[dict[str, Any]], tensors: dict[str, np.ndarray], key_doc: dict[str, Any]
) -> None:
    """Reject a rows file that does not match its tensors (plan A.4.2).

    Every row names its kind and key, ``row`` indexes the kind's primary tensor, indexes are
    unique, and every vector of a ``turn``/``speaker`` file has exactly one row.
    """
    validate_key_document(key_doc)
    kind = key_doc['identity']['kind']
    if kind not in KINDS:
        raise BankError(f'unknown kind {kind!r}')
    primary = PRIMARY_TENSOR[kind]
    if primary not in tensors:
        raise BankError(f'tensor {primary!r} is missing for kind {kind!r}')
    count = int(tensors[primary].shape[0])
    seen: set[int] = set()
    for i, row in enumerate(rows):
        missing = [f for f in _ROW_REQUIRED if f not in row]
        if missing:
            raise BankError(f'rows[{i}]: missing fields {missing}')
        index = row['row']
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < count:
            raise BankError(
                f'rows[{i}]: row {index!r} is outside tensor {primary!r} of {count} rows'
            )
        if index in seen:
            raise BankError(f'rows[{i}]: duplicate row index {index}')
        seen.add(index)
        if row['kind'] != kind or row['key_id'] != key_doc['key_id']:
            raise BankError(f'rows[{i}]: kind/key_id do not match the key document')
    if kind != 'chunk' and len(rows) != count:
        raise BankError(f'{len(rows)} rows for {count} vectors: every vector needs one row')


def rows_schema_header(key_id: str) -> dict[str, str]:
    """Safetensors metadata every bank file carries."""
    return {'schema': BANK_ROWS_SCHEMA, 'key_id': key_id}


# -- manifest ---------------------------------------------------------------------------------


def read_manifest(path: Path) -> dict[str, str]:
    """``{relative path: sha256}`` from a ``sha256sum``-style manifest (missing file: empty)."""
    pinned: dict[str, str] = {}
    if not path.is_file():
        return pinned
    for line in path.read_text(encoding='utf-8').splitlines():
        digest, _, rel = line.partition('  ')
        if digest and rel:
            pinned[rel] = digest
    return pinned


def disk_digests(layout: Layout, prefixes: tuple[str, ...] = ()) -> dict[str, str]:
    """``{relative path: sha256}`` of every file under the bank root (``.staging`` excluded)."""
    found: dict[str, str] = {}
    if not layout.root.is_dir():
        return found
    for path in sorted(layout.root.rglob('*')):
        if not path.is_file() or STAGING in path.relative_to(layout.root).parts:
            continue
        rel = layout.relative(path)
        if not prefixes or rel.startswith(prefixes):
            found[rel] = sha256_file(path)
    return found


def verify(
    layout: Layout, manifest: Path, keys_path: Path, *, prefixes: tuple[str, ...] = ()
) -> list[str]:
    """Problems between the bank on disk and the committed manifest (empty = identical).

    Names every file that differs (``MISMATCH``), is pinned but absent (``MISSING``) or is on disk
    but unlisted (``NOT PINNED``); each ``KEY.json`` must also equal its committed document.
    ``prefixes`` limits both sides to one part of the bank (one key set, the labels).
    """
    if not manifest.is_file():
        return [f'manifest not found: {manifest}']
    pinned = {
        k: v for k, v in read_manifest(manifest).items() if not prefixes or k.startswith(prefixes)
    }
    disk = disk_digests(layout, prefixes)
    problems = [
        f'MISMATCH {rel}' for rel in sorted(disk) if rel in pinned and pinned[rel] != disk[rel]
    ]
    problems += [f'MISSING {rel}' for rel in sorted(pinned.keys() - disk.keys())]
    problems += [f'NOT PINNED {rel}' for rel in sorted(disk.keys() - pinned.keys())]
    committed = json.loads(keys_path.read_text(encoding='utf-8')) if keys_path.is_file() else {}
    for rel in sorted(r for r in disk if r.endswith('/KEY.json')):
        doc = json.loads((layout.root / rel).read_text(encoding='utf-8'))
        try:
            validate_key_document(doc)
        except BankError as exc:
            problems.append(f'BAD KEY {rel}: {exc}')
            continue
        if committed.get(doc['key_id']) != doc:
            problems.append(f'KEY NOT IN {keys_path.name} {rel}')
    return problems


def append_manifest(layout: Layout, manifest: Path, keys_path: Path) -> list[str]:
    """Pin files that are new; return the new relative paths. Never changes an existing line.

    A pinned file whose digest changed, or a ``KEY.json`` that disagrees with its committed copy,
    raises :class:`BankError`: a pinned artifact is immutable.
    """
    pinned = read_manifest(manifest)
    disk = disk_digests(layout)
    changed = [rel for rel, digest in disk.items() if rel in pinned and pinned[rel] != digest]
    if changed:
        raise BankError(f'pinned files changed on disk, refusing to re-pin: {sorted(changed)}')
    committed = json.loads(keys_path.read_text(encoding='utf-8')) if keys_path.is_file() else {}
    for rel in (r for r in disk if r.endswith('/KEY.json')):
        doc = json.loads((layout.root / rel).read_text(encoding='utf-8'))
        validate_key_document(doc)
        if committed.setdefault(doc['key_id'], doc) != doc:
            raise BankError(f'{rel} differs from the committed key document {doc["key_id"]}')
    new = sorted(disk.keys() - pinned.keys())
    merged = {**pinned, **{rel: disk[rel] for rel in new}}
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(''.join(f'{merged[r]}  {r}\n' for r in sorted(merged)), encoding='utf-8')
    keys_path.write_bytes(dump_json(dict(sorted(committed.items()))))
    return new


def refuse_tampered(layout: Layout, manifest: Path, paths: Iterable[Path]) -> None:
    """Raise when any of ``paths`` is pinned and its bytes on disk no longer match the pin."""
    pinned = read_manifest(manifest)
    for path in paths:
        rel = layout.relative(path)
        if path.is_file() and rel in pinned and sha256_file(path) != pinned[rel]:
            raise BankError(f'MISMATCH {rel}: a pinned file changed; it is never overwritten')
