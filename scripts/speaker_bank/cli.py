"""Command-line options every bank-reading tool shares (``space.py``, ``vendor_sim/score.py``)."""

from __future__ import annotations

import argparse
from pathlib import Path

from speaker_bank import catalog, store


def add_bank_options(ap: argparse.ArgumentParser) -> None:
    """``--root``, ``--manifest``, ``--keys`` and ``--sets``: the bank and its pinned manifests."""
    ap.add_argument('--root', type=Path)
    ap.add_argument('--manifest', type=Path, default=store.DEFAULT_MANIFEST)
    ap.add_argument('--keys', type=Path, default=store.DEFAULT_KEYS)
    ap.add_argument('--sets', type=Path, default=catalog.DEFAULT_SETS)
