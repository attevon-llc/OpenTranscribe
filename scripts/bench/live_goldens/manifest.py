#!/usr/bin/env python3
"""The manifest of the live goldens: every golden's sha256, and what it was made from.

``manifest.json`` lists each golden fixture with its sha256, its generator and that generator's
sha256 (which the golden's own header also carries), the reference pins, the versions of Python
and the numeric libraries, the seeds, the input files, the command line, plus the sha256 of the
dependency lock and the container image digest the torch goldens are reproduced on. The block of
``GOLDENS.md`` between the markers is rendered from it. ``--check`` fails when a golden, a
generator, the lock or the rendering has changed without the manifest, which is what the unit test
``test_live_golden_manifest.py`` runs.

    backend/venv/bin/python scripts/bench/live_goldens/manifest.py --write [--date YYYY-MM-DD]
    backend/venv/bin/python scripts/bench/live_goldens/manifest.py --check
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from pathlib import Path
from typing import Any

import golden_io
import refs

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / 'manifest.json'
DOC = HERE / 'GOLDENS.md'
LOCK = HERE / 'requirements-goldens.txt'
CONTAINER_SCRIPT = HERE / 'run_diart_container.sh'
BEGIN, END = '<!-- manifest:begin -->', '<!-- manifest:end -->'
VAD_FIXTURES = 'engine/crates/ot-engine-vad/tests/fixtures/live'
LIVE_FIXTURES = 'engine/crates/ot-engine-live/tests/fixtures'
GOLDENS = [
    (f'{LIVE_FIXTURES}/la2/la2.json', 'gen_la2.py'),
    (f'{VAD_FIXTURES}/vad_iter.json', 'gen_vad_iter.py'),
    (f'{VAD_FIXTURES}/endpoint_rules.json', 'gen_endpoint_rules.py'),
    (f'{LIVE_FIXTURES}/diart/clustering.json', 'gen_diart.py'),
    (f'{LIVE_FIXTURES}/diart/aggregation.json', 'gen_diart.py'),
    (f'{LIVE_FIXTURES}/diart/clustering_many.json', 'gen_diart_many.py'),
    (f'{LIVE_FIXTURES}/voiceprint/voiceprint.json', 'gen_voiceprint.py'),
    (f'{LIVE_FIXTURES}/archive_keys_golden.json', 'gen_archive_keys.py'),
]


def image_digest() -> str:
    """The container image reference pinned in ``run_diart_container.sh``."""
    m = re.search(r"^image='([^']+@sha256:[0-9a-f]{64})'$", CONTAINER_SCRIPT.read_text(), re.M)
    if m is None:
        raise refs.RefError(f'{CONTAINER_SCRIPT}: no digest-pinned image')
    return m[1]


def entry(path: str, generator: str) -> dict[str, Any]:
    """The manifest entry of one golden, read from the file and its header."""
    file = refs.REPO / path
    header = json.loads(file.read_text(encoding='utf-8'))
    return {
        'path': path,
        'sha256': refs.sha256_file(file),
        'generator': f'scripts/bench/live_goldens/{generator}',
        'generator_sha256': refs.sha256_file(HERE / generator),
        'header_generator_sha256': header['generator']['sha256'],
        'references': {k: v['commit'] for k, v in header['references'].items()},
        'versions': header['versions'],
        'seeds': header['seeds'],
        'inputs': header['inputs'],
        'command': header['command'],
    }


def build(date: str) -> dict[str, Any]:
    """Returns the manifest document for the goldens on disk."""
    return {
        'schema': 'ot-live-golden-manifest/v1',
        'generated': date,
        'lock_sha256': refs.sha256_file(LOCK),
        'container_image': image_digest(),
        'goldens': [entry(p, g) for p, g in GOLDENS],
    }


def render(doc: dict[str, Any]) -> str:
    """The generated block of ``GOLDENS.md``."""
    pins = refs.load_refs()
    lines = [
        f'Generated {doc["generated"]} from `manifest.json` (do not edit between the markers).',
        '',
        f'- dependency lock: `requirements-goldens.txt`, sha256 `{doc["lock_sha256"]}`',
        f'- container image: `{doc["container_image"]}`',
        '',
    ]
    for ref_id, pin in pins.items():
        lines += [
            f'### {ref_id}',
            '',
            f'`{pin["repo"]}` at `{pin["commit"]}` ({pin["licence"]})',
            '',
        ]
        lines += [f'- `{rel}`: `{digest}`' for rel, digest in pin['files'].items()] + ['']
        for g in doc['goldens']:
            if ref_id not in g['references']:
                continue
            lines += [
                f'Golden `{g["path"]}`',
                '',
                f'- sha256 `{g["sha256"]}`',
                f'- generator `{g["generator"]}` sha256 `{g["generator_sha256"]}`',
                f'- versions {json.dumps(g["versions"])}; seeds {json.dumps(g["seeds"])}',
                f'- inputs {json.dumps(g["inputs"])}',
                f'- command `{g["command"]}`',
                '',
            ]
    others = [g for g in doc['goldens'] if not g['references']]
    for g in others:
        lines += [
            f'### {Path(g["path"]).name} (no third-party reference)',
            '',
            f'- `{g["path"]}` sha256 `{g["sha256"]}`',
            f'- generator `{g["generator"]}` sha256 `{g["generator_sha256"]}`',
            f'- versions {json.dumps(g["versions"])}; seeds {json.dumps(g["seeds"])}',
            f'- command `{g["command"]}`',
            '',
        ]
    return '\n'.join(lines).rstrip() + '\n'


def splice(text: str, block: str) -> str:
    """``text`` with the generated block replaced."""
    head, _, rest = text.partition(BEGIN)
    _, _, tail = rest.partition(END)
    return f'{head}{BEGIN}\n{block}{END}{tail}'


def current(text: str) -> str:
    """The generated block now in ``GOLDENS.md``."""
    return text.partition(BEGIN)[2].partition(END)[0].removeprefix('\n')


def comparable(doc: dict[str, Any]) -> dict[str, Any]:
    """The manifest without the date, which a check ignores."""
    return {k: v for k, v in doc.items() if k != 'generated'}


def problems() -> list[str]:
    """What is out of step: golden vs manifest, generator vs golden header, the rendering."""
    on_disk = json.loads(MANIFEST.read_text(encoding='utf-8'))
    fresh = build(on_disk['generated'])
    found = [
        f'{a["path"]}: changed without a manifest entry (rerun manifest.py --write)'
        for a, b in zip(fresh['goldens'], on_disk['goldens'], strict=False)
        if a != b
    ]
    found += [
        f'{g["path"]}: written by a different generator than the one on disk (regenerate it)'
        for g in fresh['goldens']
        if g['generator_sha256'] != g['header_generator_sha256']
    ]
    if comparable(fresh) != comparable(on_disk):
        found.append('manifest.json is out of date')
    if current(DOC.read_text(encoding='utf-8')) != render(on_disk):
        found.append('GOLDENS.md block is out of date')
    return found


def main(argv: list[str] | None = None) -> int:
    """Writes or checks the manifest; returns the exit code."""
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--write', action='store_true')
    mode.add_argument('--check', action='store_true')
    ap.add_argument('--date', default=datetime.datetime.now().astimezone().date().isoformat())
    args = ap.parse_args(argv)
    if args.write:
        doc = build(args.date)
        MANIFEST.write_text(golden_io.dumps(doc), encoding='utf-8')
        DOC.write_text(splice(DOC.read_text(encoding='utf-8'), render(doc)), encoding='utf-8')
        print(f'wrote {MANIFEST} and {DOC}')
        return 0
    found = problems()
    for line in found:
        print(line, file=sys.stderr)
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
