#!/usr/bin/env python3
"""Ratchet for ``noUncheckedIndexedAccess`` errors in the frontend.

``arr[i]`` and record lookups are typed as present by default, so an out-of-range index or a missing
key is ``undefined`` at runtime with no compiler warning. ``frontend/tsconfig.json`` sets
``noUncheckedIndexedAccess`` (TypeScript tsconfig reference), so ``npm run check`` enforces it too;
``frontend/tsconfig.ratchets.json`` adds the two noUnused* flags on top. The guard runs svelte-check
against that config (one run shared with ``check_svelte_unused.py``) and counts the ERROR
diagnostics that are not unused-symbol codes per file. The baseline is empty and on the ZERO list.

Counts may only shrink against ``baselines/nuia.txt``. Output that is not the expected shape
fails closed (exit 2).

Usage:
    check_nuia_ratchet.py [--root DIR] [--baseline FILE] [--svelte-check-output PATH]
                          [--timeout SEC] [--tighten]
    check_nuia_ratchet.py --write-baseline --reason TEXT [--force]
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _svelte_check as sc


def _select(record: dict) -> str | None:
    if record.get('type') != 'ERROR' or record.get('code') in sc.UNUSED_CODES:
        return None  # unused-symbol errors belong to check_svelte_unused.py
    return f'frontend/{sc.filename_of(record, "error diagnostic")}'


RATCHET = sc.Ratchet(
    baseline=Path(__file__).resolve().parent / 'baselines' / 'nuia.txt',
    description=__doc__.split('\n\n')[0],
    select=_select,
    unit='unchecked index access error(s)',
    problem_label='noUncheckedIndexedAccess',
    ok_message=lambda current: (
        f'noUncheckedIndexedAccess ratchet ok: {sum(current.values())} in {len(current)} files'
    ),
)


def parse(text: str) -> dict[str, int]:
    """ERROR diagnostics per file as ``frontend/<path>`` -> count."""
    return sc.parse(text, RATCHET)


def main(argv: list[str] | None = None) -> int:
    """Check the baseline of not-yet-typed-in-annotations findings; return non-zero on regression."""
    return sc.main(RATCHET, argv)


if __name__ == '__main__':
    sys.exit(main())
