"""Where a built dataset's records live: ``loadtest-results/datasets/<id>/`` (plan 7.4).

``manifest.json``  tier, seed, seed-bundle hash, core SHA, migration head, counts, timings. A
                   provisional one (``"complete": false``: media mode and id blocks only) is
                   written before the first row, so ``clean`` can undo a build that failed part way.
``files.jsonl``    one line per built file (uuid, owner, canary, upload time, object keys)
``roster.jsonl``   one line per active bot (persona, group, owned files, canaries)

The bot password is never written here: it comes from ``OTLOAD_BOT_PASSWORD`` and is hashed once.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterable
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.core.env import env_str

DEFAULT_ROOT = Path("loadtest-results")
BOT_AUTH_ENV = "OTLOAD_BOT_PASSWORD"


class DatasetNotFoundError(RuntimeError):
    """No manifest exists for the requested dataset id."""


def dataset_dir(root: Path, dataset: str) -> Path:
    """The directory of dataset ``dataset`` under ``root``."""
    return root / "datasets" / dataset


def bot_password() -> str:
    """The bot password from the environment; refuses to fall back to anything else."""
    value = env_str(BOT_AUTH_ENV)
    if not value:
        raise SystemExit(f"{BOT_AUTH_ENV} must be set (the bot password is never read from a file)")
    return value


def core_sha() -> str:
    """The checkout's commit, or ``CORE_SHA`` from the environment, or ``unknown``."""
    if pinned := env_str("CORE_SHA"):
        return pinned
    git = shutil.which("git")
    if git is None:
        return "unknown"
    try:
        out = subprocess.run(  # noqa: S603 - argv is fixed, no user input  # nosec B603 - argv is fixed, no user input
            [git, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, check=True
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]], *, append: bool = False) -> None:
    """Write (or append) ``rows`` one JSON object per line."""
    with path.open("a" if append else "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")


def read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Stream the objects of a jsonl file."""
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            yield json.loads(line)


def read_manifest(root: Path, dataset: str, *, require_complete: bool = False) -> dict[str, Any]:
    """The manifest of a dataset; ``require_complete`` refuses the provisional one of an unfinished build."""
    path = dataset_dir(root, dataset) / "manifest.json"
    if not path.is_file():
        raise DatasetNotFoundError(f"no manifest at {path}: run `build` first")
    manifest: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if require_complete and not manifest.get("complete", True):
        raise DatasetNotFoundError(
            f"the build of {dataset!r} did not finish ({path} is provisional): "
            "`clean --yes` it and build again"
        )
    return manifest


def write_manifest(root: Path, dataset: str, manifest: dict[str, Any]) -> Path:
    """Write ``manifest.json`` for ``dataset``."""
    out = dataset_dir(root, dataset)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path
