"""Every compose file of a checkout, wherever decision D2 put it.

The base file is at the repository root; mode overlays, optional service sets and the dev
and test sets are under ``deploy/compose/``. A test that walks "every compose file" calls
``compose_files`` and never globs the root: a root glob finds one file since the move, and a
walk over one file passes without checking anything.
"""

from __future__ import annotations

import shutil
from pathlib import Path

PATTERN = "docker-compose*.yml"
#: Folders that hold compose files, relative to the repository root.
COMPOSE_DIRS = ("", "deploy/compose", "deploy/compose/services", "deploy/compose/dev")
#: The overlay table ``opentr.sh`` reads the compose chain from, relative to the repository root.
OVERLAY_TABLE = "deploy/compose/overlays.tsv"


def compose_files(root: Path) -> list[Path]:
    """The base file, then every overlay, sorted within each folder."""
    return [path for folder in COMPOSE_DIRS for path in sorted((root / folder).glob(PATTERN))]


def overlay_files(root: Path) -> list[Path]:
    """Every compose file but the base one."""
    return compose_files(root)[1:]


def copy_compose_files(root: Path, target: Path) -> None:
    """Copy every compose file of ``root``, and the overlay table, to the same path under ``target``.

    ``opentr.sh`` reads each overlay's file from ``deploy/compose/overlays.tsv`` at run time, so a
    scratch checkout without the table cannot build a chain.
    """
    for path in [*compose_files(root), root / OVERLAY_TABLE]:
        copy = target / path.relative_to(root)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(path, copy)
