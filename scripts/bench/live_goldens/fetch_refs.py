#!/usr/bin/env python3
"""Download the pinned reference implementations of ``refs.toml`` and verify their hashes.

Files land in ``.claude/tmp/live-refs/<id>/`` (git-ignored) unless ``--refs-dir`` says otherwise::

    backend/venv/bin/python scripts/bench/live_goldens/fetch_refs.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import refs


def main(argv: list[str] | None = None) -> int:
    """Fetches every reference, or the named ones; returns the exit code."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('ids', nargs='*', help='reference ids (default: all)')
    ap.add_argument('--refs-dir', type=Path, default=refs.DEFAULT_REFS_DIR)
    args = ap.parse_args(argv)
    for ref_id in args.ids or list(refs.load_refs()):
        try:
            root = refs.fetch(ref_id, args.refs_dir)
        except refs.RefError as exc:
            print(f'error: {exc}', file=sys.stderr)
            return 1
        print(f'{ref_id}: verified under {root}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
