#!/usr/bin/env python3
r"""Pick the files of a soak or speed run from a local media corpus's manifest.

The corpus is a directory of media files with a ``manifest.tsv`` beside or apart from it. The
manifest needs the columns ``path`` (relative to the corpus root), ``file_duration_s`` and
``status``; rows whose status starts with ``duplicate`` or whose path is empty are left out.
The selection is a JSON document (``ot-soak-selection/v1``) that ``stack-app-runs.py soak``
describes; it carries the parameters and the seed, so the same call gives the same selection.

    soak_corpus_manifest.py --manifest manifest.tsv --select speed --seed 1 --out speed.json
    soak_corpus_manifest.py --manifest manifest.tsv --select long --count 8 --seed 1 --out long.json
    soak_corpus_manifest.py --manifest manifest.tsv --select soak --seed 7 --out soak.json

``--select speed``: stratified by duration, ``--per-tier`` files (default 6) from each of
under 60, 60-120, 120-180 and over 180 minutes. ``--select long``: the ``--count`` longest.
``--select soak``: every row, shuffled. ``--materialize DIR`` also makes DIR a folder a local watch
source can import from: one hardlink per selected file (named ``NNNNN_<file name>``), plus
``DIR.selection.json`` beside it. Never a copy, and never a symlink (the watch-source scanner skips
symlinks), so DIR must be on the corpus's filesystem; nothing is deleted. The corpus root is ``--corpus-root`` or the environment
variable OT_SOAK_CORPUS_ROOT. Exit codes: 0 written, 2 usage or an unreadable manifest.
"""

from __future__ import annotations

import argparse
import csv
import errno
import json
import os
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SCHEMA = 'ot-soak-selection/v1'
TIER_BOUNDS_MIN = (60, 120, 180)
TIER_NAMES = ('lt60', '60-120', '120-180', 'gt180')
DEFAULT_PER_TIER = 6
DEFAULT_LONG_COUNT = 10


class _SeededRandom(random.Random):
    """Reproducible sampling for fixtures and benchmarks (not security-sensitive)."""


def read_manifest(path: Path) -> tuple[list[dict[str, Any]], int]:
    """Usable rows (``path``, ``duration_s``) and the count of rows left out.

    A row is left out when its status starts with ``duplicate``, its path is empty or its
    duration is not a positive number. Rows are returned sorted by path so the selection does
    not depend on the order of the manifest.
    """
    rows: list[dict[str, Any]] = []
    skipped = 0
    with path.open(encoding='utf-8', newline='') as fh:
        reader = csv.DictReader(fh, delimiter='\t')
        missing = {'path', 'file_duration_s', 'status'} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f'manifest lacks the columns {sorted(missing)}')
        for raw in reader:
            rel = (raw['path'] or '').strip()
            status = (raw['status'] or '').strip().lower()
            try:
                duration = float(raw['file_duration_s'])
            except (TypeError, ValueError):
                duration = 0.0
            if not rel or status.startswith('duplicate') or duration <= 0:
                skipped += 1
                continue
            rows.append({'path': rel, 'duration_s': duration})
    rows.sort(key=lambda r: r['path'])
    return rows, skipped


def tier_of(duration_s: float) -> str:
    """The duration tier name of a file (lower bound inclusive)."""
    minutes = duration_s / 60
    for bound, name in zip(TIER_BOUNDS_MIN, TIER_NAMES, strict=False):
        if minutes < bound:
            return name
    return TIER_NAMES[-1]


def select(
    rows: Sequence[dict[str, Any]],
    mode: str,
    seed: int,
    per_tier: int = DEFAULT_PER_TIER,
    count: int = DEFAULT_LONG_COUNT,
) -> list[dict[str, Any]]:
    """The chosen rows, tagged with their tier, in the order a run should take them."""
    rng = _SeededRandom(seed)
    tagged = [{**r, 'tier': tier_of(r['duration_s'])} for r in rows]
    if mode == 'long':
        return sorted(tagged, key=lambda r: (-r['duration_s'], r['path']))[:count]
    if mode == 'soak':
        rng.shuffle(tagged)
        return tagged
    chosen: list[dict[str, Any]] = []
    for name in TIER_NAMES:
        pool = [r for r in tagged if r['tier'] == name]
        chosen.extend(rng.sample(pool, min(per_tier, len(pool))))
    return chosen


def build_selection(
    manifest: Path,
    mode: str,
    seed: int,
    corpus_root: str,
    per_tier: int = DEFAULT_PER_TIER,
    count: int = DEFAULT_LONG_COUNT,
) -> dict[str, Any]:
    """The selection document: parameters, tier counts and the files."""
    rows, skipped = read_manifest(manifest)
    files = select(rows, mode, seed, per_tier, count)
    params: dict[str, Any] = {'select': mode, 'seed': seed, 'manifest_rows': len(rows)}
    params['rows_left_out'] = skipped
    if mode == 'speed':
        params['per_tier'] = per_tier
    if mode == 'long':
        params['count'] = count
    return {
        'schema': SCHEMA,
        'params': params,
        'corpus_root': corpus_root,
        'tier_counts': {n: sum(f['tier'] == n for f in files) for n in TIER_NAMES},
        'files': files,
    }


def same_filesystem(a: Path, b: Path) -> bool:
    """True when both paths are on one filesystem (the only place a hardlink can reach)."""
    return a.stat().st_dev == b.stat().st_dev


def materialize(selection: dict[str, Any], root: Path, dest: Path) -> list[str]:
    """Hardlink every selected file into ``dest``; the link names, in selection order.

    All sources are checked first, so a bad selection links nothing. A name that already exists
    is accepted only when it is the same file (a re-run); nothing is ever removed or overwritten.
    Raises ``ValueError`` for a missing or escaping source, a name clash, or ``dest`` on another
    filesystem than the corpus.
    """
    real_root = root.resolve()
    sources: list[Path] = []
    for item in selection['files']:
        src = (real_root / item['path']).resolve()
        if real_root not in src.parents or not src.is_file():
            raise ValueError(f'not a file inside the corpus root: {item["path"]}')
        sources.append(src)
    dest.mkdir(parents=True, exist_ok=True)
    if not same_filesystem(real_root, dest.resolve()):
        raise ValueError(
            'the corpus and the destination are on different filesystems: hardlinks need one '
            '(the scanner skips symlinks and media is never copied)'
        )
    names: list[str] = []
    for index, (item, src) in enumerate(zip(selection['files'], sources, strict=True)):
        link = dest / f'{index:05d}_{Path(item["path"]).name}'
        try:
            os.link(src, link)
        except FileExistsError:
            if not link.samefile(src):
                raise ValueError(f'{link} exists and is another file') from None
        except OSError as exc:
            raise ValueError(
                f'cannot link {item["path"]}: {errno.errorcode.get(exc.errno or 0)}'
            ) from exc
        names.append(link.name)
    return names


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--manifest', type=Path, required=True, help='manifest.tsv')
    ap.add_argument('--select', choices=('speed', 'long', 'soak'), required=True)
    ap.add_argument('--seed', type=int, required=True)
    ap.add_argument('--out', type=Path, help='write the selection json here')
    ap.add_argument('--materialize', type=Path, metavar='DIR', help='hardlink the files into DIR')
    ap.add_argument('--corpus-root', default=os.environ.get('OT_SOAK_CORPUS_ROOT'))
    ap.add_argument('--per-tier', type=int, default=DEFAULT_PER_TIER, help='speed: files per tier')
    ap.add_argument('--count', type=int, default=DEFAULT_LONG_COUNT, help='long: how many')
    return ap


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    args = build_parser().parse_args(argv)
    if not (args.out or args.materialize):
        print('give --out and/or --materialize', file=sys.stderr)
        return 2
    if not args.corpus_root:
        print('name the corpus root: --corpus-root or OT_SOAK_CORPUS_ROOT', file=sys.stderr)
        return 2
    try:
        doc = build_selection(
            args.manifest, args.select, args.seed, args.corpus_root, args.per_tier, args.count
        )
    except (OSError, ValueError) as exc:
        print(f'soak-corpus-manifest: {exc}', file=sys.stderr)
        return 2
    if args.materialize:
        try:
            names = materialize(doc, Path(args.corpus_root), args.materialize)
        except ValueError as exc:
            print(f'soak-corpus-manifest: {exc}', file=sys.stderr)
            return 2
        for item, name in zip(doc['files'], names, strict=True):
            item['link'] = name
        doc['materialized'] = args.materialize.name
        beside = args.materialize.parent / f'{args.materialize.name}.selection.json'
        beside.write_text(json.dumps(doc, indent=1), encoding='utf-8')
    if args.out:
        args.out.write_text(json.dumps(doc, indent=1), encoding='utf-8')
    print(json.dumps({'files': len(doc['files']), 'tier_counts': doc['tier_counts']}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
