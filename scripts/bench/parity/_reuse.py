"""Load the repo's existing scoring helpers instead of re-implementing them.

The helpers live under ``backend/`` and are imported lazily so the scorers' own modules import on
a bare interpreter. ``backend/`` is put on ``sys.path`` once, relative to this checkout, so it
works from a git worktree as well as the main tree.
"""

from __future__ import annotations

import importlib.util
import sys
from functools import lru_cache
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[3]
_BACKEND = REPO_ROOT / 'backend'


def ensure_backend_importable() -> None:
    """Make ``import app...`` resolve to this checkout's ``backend/app``."""
    if str(_BACKEND) not in sys.path:
        sys.path.insert(0, str(_BACKEND))


@lru_cache(maxsize=1)
def nxt_module() -> ModuleType:
    """``app.scripts.corpus_injection.nxt``: the one place the stdlib XML parser is trusted."""
    ensure_backend_importable()
    import app.scripts.corpus_injection.nxt as nxt

    return nxt


@lru_cache(maxsize=1)
def diarization_metrics() -> ModuleType:
    """``tests.fixtures.diarization_scoring`` (numpy + scipy only): ``wser``, ``cpwer``, ``EXCLUDE``."""
    ensure_backend_importable()
    import tests.fixtures.diarization_scoring as dm

    return dm


@lru_cache(maxsize=1)
def earnings21_scorer() -> ModuleType:
    """``backend/scripts/score_earnings21_cpwer.py``, loaded by path (it is not a package).

    Importing it sets up root logging and extends ``sys.path``; both are harmless here.
    """
    path = _BACKEND / 'scripts' / 'score_earnings21_cpwer.py'
    spec = importlib.util.spec_from_file_location('score_earnings21_cpwer', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
