#!/usr/bin/env python3
r"""Print the one bank key set that matches a producer, kind, execution, math and segmentation.

The lite-parity driver (``run-lite-parity.sh``) learns each leg's key id this way after the leg
wrote it, so no id is copied by hand between legs. Exit 0 with the id on stdout; 3 when no key
matches (a leg that has not run); 2 when more than one does (name more fields).

    backend/venv/bin/python scripts/bench/lite_parity/find_key.py --producer rust-embed \
        --execution cpu --segmentation system:<leg A key>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ''):  # run as a script: put ``scripts/bench`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from speaker_bank import store

EXIT_NONE = 3
EXIT_AMBIGUOUS = 2


def segmentation_name(segmentation: dict[str, Any]) -> str:
    """The ``--segmentation`` spelling of a key's segmentation identity."""
    kind = segmentation.get('kind')
    if kind == 'system':
        return f'system:{segmentation.get("chunk_key_id")}'
    if kind == 'vendor-sim':
        return f'vendor-sim:{segmentation.get("recipe")}'
    return str(kind)


def matches(identity: dict[str, Any], want: dict[str, str | None]) -> bool:
    """Whether a key identity has every field ``want`` names (``None`` matches anything)."""
    policy = identity.get('policy', {})
    have = {
        'producer': identity.get('producer'),
        'kind': identity.get('kind'),
        'execution': policy.get('execution'),
        'math': policy.get('math'),
        'segmentation': segmentation_name(identity.get('segmentation', {})),
    }
    return all(v is None or have[k] == v for k, v in want.items())


def main(argv: list[str] | None = None) -> int:
    """Print the matching key id, or exit 3 (none) or 2 (several)."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--root', type=Path, help='bank root (default: the main checkout bank)')
    ap.add_argument('--producer', required=True)
    ap.add_argument('--kind')
    ap.add_argument('--execution', help='cpu, cuda or another producer execution')
    ap.add_argument('--math', help='fp32 or tf32')
    ap.add_argument('--segmentation', help='system:<key_id> or vendor-sim:<recipe slug>')
    args = ap.parse_args(argv)
    root = (args.root or store.default_root()).resolve()
    want = {k: getattr(args, k) for k in ('producer', 'kind', 'execution', 'math', 'segmentation')}
    found = sorted(
        path.parent.name
        for path in (root / 'sets').glob('*/KEY.json')
        if matches(json.loads(path.read_text(encoding='utf-8'))['identity'], want)
    )
    if not found:
        print(f'find_key: no key matches {want}', file=sys.stderr)
        return EXIT_NONE
    if len(found) > 1:
        print(f'find_key: {len(found)} keys match {want}: {found}', file=sys.stderr)
        return EXIT_AMBIGUOUS
    print(found[0])
    return 0


if __name__ == '__main__':
    sys.exit(main())
