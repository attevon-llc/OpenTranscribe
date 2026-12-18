"""bandit's ``exclude_dirs`` skips every developer venv and the tests, and nothing else.

bandit 1.9.4 (``core/manager.py``, ``_is_file_included``) drops a path when any entry is an
fnmatch glob matching it OR a substring of it. Two real failures follow from that rule:

* A bare ``"tests"`` also skipped app modules whose name contains it
  (``api/endpoints/asr_connection_tests.py`` and two siblings: 0 lines scanned), so the scan of
  three outbound-connection endpoints passed by never looking at them.
* ``"/venv/"`` alone let the recursive push-stage hook walk ``backend/venv-eval`` (the RAG judge
  venv the docs tell you to create): 5.0M lines of site-packages and 2,105 findings.

bandit is not installed in the test environment, so ``_excluded`` restates that one rule.
"""

from __future__ import annotations

import tomllib
from fnmatch import fnmatch
from functools import cache
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]


@cache
def _entries() -> tuple[str, ...]:
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return tuple(config["tool"]["bandit"]["exclude_dirs"])


def _excluded(path: str, entries: tuple[str, ...]) -> bool:
    return any(fnmatch(path, entry) or entry in path for entry in entries)


@pytest.mark.unit
@pytest.mark.parametrize(
    "path",
    [
        "backend/venv/lib/python3.12/site-packages/pkg/mod.py",
        "backend/venv-eval/lib/python3.12/site-packages/pkg/mod.py",
        "backend/venv-scratch/lib/pkg/mod.py",  # any future sibling: why the entry is a glob
        "backend/.venv/lib/pkg/mod.py",
        "backend/tests/unit/test_x.py",
        "frontend/node_modules/pkg/mod.py",
    ],
)
def test_developer_venvs_and_tests_are_not_scanned(path: str) -> None:
    assert _excluded(path, _entries()), f"bandit would scan {path}"


@pytest.mark.unit
@pytest.mark.parametrize(
    "path",
    [
        "backend/app/api/endpoints/asr/asr_connection_tests.py",
        "backend/app/services/venv_probe.py",
        "backend/app/main.py",
        "backend/alembic/env.py",
        ".claude/skills/x/script.py",
    ],
)
def test_application_code_is_scanned(path: str) -> None:
    assert not _excluded(path, _entries()), f"bandit would skip {path}"


@pytest.mark.unit
def test_the_rule_catches_the_two_entries_that_failed() -> None:
    assert _excluded("backend/app/api/endpoints/asr/asr_connection_tests.py", ("tests",))
    assert not _excluded("backend/venv-eval/lib/mod.py", ("/venv/",))
