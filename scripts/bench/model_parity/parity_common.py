"""Shared helpers of the model parity harness (the Rust pipeline design notes).

Standard library only, so every script's ``--help`` and the unit tests run without torch. JSON
writing, hashing and the GPU guard are the native-Whisper harness's (``scripts/bench/wn_oracle/wn_common``);
this module adds the parity-specific paths and the two seeded-selection rules the set builder and
the oracles share.

Run oracle scripts as ``python -I``: isolated mode drops the script directory from ``sys.path``, so
every script here starts with ``sys.path.insert(0, str(Path(__file__).resolve().parent))`` and
reaches ``wn_common`` through this module.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'wn_oracle'))
from wn_common import dump_json, refuse_forbidden_gpu, sha256_file, write_manifest

REPO = Path(__file__).resolve().parents[3]

__all__ = [
    'BACKEND',
    'FIXTURES',
    'REPO',
    'SETS_MANIFEST',
    'THRESHOLDS',
    'dump_json',
    'inputs_dir',
    'load_json',
    'main_checkout',
    'oracle_dir',
    'refuse_forbidden_gpu',
    'seeded_sample',
    'sha256_file',
    'work_dir',
    'write_manifest',
]

BACKEND = REPO / 'backend'
FIXTURES = BACKEND / 'tests' / 'fixtures' / 'model_parity'
SETS_MANIFEST = REPO / 'docs' / 'results' / 'benchmark-corpus' / 'model_parity_sets.json'
THRESHOLDS = REPO / 'docs' / 'results' / 'benchmark-corpus' / 'parity_thresholds.json'

# One fixed seed for every sampled set: a change is a deliberate re-cut of the sets, recorded in the
# manifest's ``build.seed`` and caught by the derived-input checksums.
SEED = 20261205


def main_checkout() -> Path:
    """The main checkout, where the git-ignored work tree lives (works from any worktree)."""
    common = subprocess.run(
        ['git', '-C', str(REPO), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()
    return Path(common).parent


def work_dir() -> Path:
    """The reference-output folder: ``MODEL_PARITY_WORK``, else ``<main checkout>/benchmark/model_parity``.

    It lives outside git and is created by hand once (``mkdir -p``); a missing folder stops the
    run with one line, so a typo in the variable never fills a new tree.
    """
    override = os.environ.get('MODEL_PARITY_WORK')
    path = Path(override) if override else main_checkout() / 'benchmark' / 'model_parity'
    if not path.is_dir():
        raise SystemExit(
            f'MODEL_PARITY_WORK folder missing: {path} (create it or set MODEL_PARITY_WORK)'
        )
    return path


def inputs_dir() -> Path:
    """Return the directory that holds the generated oracle inputs."""
    return work_dir() / 'inputs'


def models_dir() -> Path:
    """The app's model cache (``MODEL_CACHE_DIR``, default ``<main checkout>/models``)."""
    override = os.environ.get('MODEL_CACHE_DIR')
    return Path(override) if override else main_checkout() / 'models'


def oracle_dir(model: str, input_sha: str) -> Path:
    """Where one oracle's cached output lives; the input sha is the cache key."""
    return work_dir() / 'oracle' / model / input_sha


def load_json(path: Path) -> Any:
    """Return the parsed JSON document at ``path``."""
    return json.loads(path.read_text(encoding='utf-8'))


def seeded_sample(items: list[Any], count: int, salt: str) -> list[Any]:
    """``count`` items chosen by a seeded shuffle, returned in their original order.

    ``salt`` separates the sets that sample the same pool, so changing one set's size never moves
    another's choice. Raises when the pool is smaller than ``count``: a short set must be loud.
    """
    if count > len(items):
        raise ValueError(f'{salt}: asked for {count} of {len(items)} items')
    rng = random.Random(f'{SEED}:{salt}')
    picked = sorted(rng.sample(range(len(items)), count))
    return [items[i] for i in picked]
